"""One native OmO turn per call. A dispatched turn may already have edited files."""
import json
import math
import os
import re
from pathlib import Path
import pwd
import shutil
import signal
import subprocess
import tempfile
import threading
import time

from .native import Native, NativeError
from . import workflows, dialogue


# Operator opt-in only: trusted project settings that keep OmO's builtin MCP extension unloaded.
BLOCK_MCP_SETTINGS = b'{"disabledBuiltinExtensions":["mcp"]}\n'
# Any existing root entry OmO or a sibling agent could trust once --approve is set.
TRUSTED_ROOT_ENTRIES = (".omo", ".pi", ".claude", ".mcp.json", ".agents", ".codex", ".cursor", ".gemini",
                        ".opencode", "opencode.json", ".vscode")


class OmoChatError(RuntimeError):
    def __init__(self, code, *, dispatched=False):
        self.code = code
        self.dispatched = dispatched
        super().__init__(code)


class _AccountTurn(Native):
    """Use the native account store in place. Reuse classic RPC framing and deadlines."""

    def __init__(self, cwd, timeout, engineering, workflow="direct", tool_names=None, supervised=False, channel=None,
                 block_mcp=False):
        profile_file = Path(__file__).resolve().with_name("omo_profile.json")
        profile = json.loads(profile_file.read_text()) if profile_file.exists() else {}
        binary = os.environ.get("HARNESS_OMO_BIN") or profile.get("binary") or shutil.which("omo")
        self.home = Path(os.environ.get("HARNESS_OMO_HOME") or profile.get("home") or Path.home()).resolve(strict=True)
        if not binary or not os.path.isabs(binary):
            raise NativeError("omo_missing")
        super().__init__(cwd, binary=binary, seconds=timeout)
        self.channel = channel
        self.questions = {}
        self.receipts = {}
        self.last_activity = 0.0
        self.engineering = engineering
        self.supervised = engineering or supervised
        self.workflow = workflow
        self.tool_names = tool_names or workflows.BASE_TOOLS
        self.block_mcp = block_mcp
        self.invoked = False
        self.idle = False
        self.turns = 0
        self.dispatched = False

    def __enter__(self):
        home = self.home
        if not home.is_dir():
            raise NativeError("native_home_missing")
        agent = home / ".omo" / "agent"
        if self.engineering and (home == self.folder or self.folder in home.parents
                                 or self.folder == agent or self.folder in agent.parents
                                 or agent in self.folder.parents):
            raise NativeError("unsafe_working_directory")
        env = {"HOME": str(home), "OMO_CODING_AGENT_DIR": str(agent),
               "PATH": ":".join((str(Path(self.binary).parent), "/opt/homebrew/bin",
                                  "/usr/local/bin", "/usr/bin", "/bin")),
               "TMPDIR": tempfile.gettempdir(), "PI_OFFLINE": "1", "PI_TELEMETRY": "0"}
        # OS-managed account lookup needs USER; derive it from the trusted UID, never the parent env.
        try:
            env["USER"] = pwd.getpwuid(os.getuid()).pw_name
        except KeyError:
            pass
        # OmO selects the provider and model itself; the harness never names or vets a route.
        args = [self.binary, "--offline", "--mode", "rpc", "--no-session", "--no-model-fallback",
                "--no-recommended-models", "--omo-senpi-telemetry-disabled",
                "--omo-senpi-memory-disabled", "--omo-senpi-builtin-mcps-disabled",
                "--no-extensions", "--no-skills", "--no-prompt-templates"]
        if self.engineering:
            tools = list(self.tool_names)
            if self.channel:
                tools += ["ask_user_question", "request_user_input"]
            if self.block_mcp:
                tools = [tool for tool in tools if tool != "tool_search" and not tool.startswith("mcp")]
            args += ["--tools", ",".join(tools), "--permission", "external_directory=deny"]
            if self.workflow == "direct" and not self.block_mcp:
                # A bounded edit does not need nested agent loops.
                args += ["--no-nested-agents"]
            if self.block_mcp:
                # --approve trusts only the controller-owned overlay; ask() refused every other root config.
                args += ["--no-context-files", "--no-nested-agents", "--approve"]
        else:
            args += ["--no-tools", "--system-prompt", "Answer the supplied message directly.",
                     "--no-context-files", "--approve" if self.block_mcp else "--no-approve",
                     "--no-nested-agents", "--permission-preset", "read-only"]
        self.process = subprocess.Popen(args, env=env, cwd=self.folder, stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=not self.supervised)
        self.storage_denied = False
        self.stderr_reader = threading.Thread(target=self._discard_stderr, daemon=True)
        self.stderr_reader.start()
        try:
            info = self.command("get_protocol_info")
            if info.get("protocolVersion") != 1 or info.get("mode") != "classic":
                raise NativeError("unsupported_rpc")
            if self.channel:
                if "ui_answer_ledger" not in info.get("capabilities", []):
                    raise NativeError("unsupported_dialogue_rpc")
                self.command("set_client_info", width=80, capabilities=["interactive_user", "question"])
            state = self.status()
            self.native_session_id = state.get("sessionId")
            # Receipt only: record whatever route OmO reports, never reject on it.
            actual = state.get("model")
            actual = actual if isinstance(actual, dict) else {}
            self.selected_model = {key: actual[field] for key, field in (("provider", "provider"), ("model", "id"))
                                   if isinstance(actual.get(field), str) and actual[field]}
            if state.get("pendingDialogs") or state.get("pendingQuestions"):
                raise NativeError("operator_input_required")
            preset = state.get("effectivePermissionPreset")
            if self.engineering and preset in {"full-access", "workspace"}:
                self.command("set_permission_preset", permissionPreset="auto")
                state = self.status()
                if state.get("effectivePermissionPreset") != "auto":
                    raise NativeError("unsafe_permission_preset")
            permitted = {"auto", "read-only", "accept-edits", "ask"} if self.engineering else {"read-only"}
            if state.get("effectivePermissionPreset") not in permitted or state.get("permissionPresetStatus") != "applied":
                raise NativeError("unsafe_permission_preset")
            if self.block_mcp and not _mcp_absent(self.command("get_commands").get("commands")):
                raise NativeError("native_mcp_not_blocked")
        except BaseException as exc:
            self.close()
            if isinstance(exc, NativeError) and str(exc) == "rpc_eof" and self.storage_denied:
                raise NativeError("native_profile_write_denied") from None
            raise
        return self

    def _discard_stderr(self):
        # Classify this startup failure without retaining native diagnostic text.
        tail = b""
        profile = os.fsencode(self.home / ".omo").lower() + b"/"
        while chunk := os.read(self.process.stderr.fileno(), 4096):
            fragment = (tail + chunk).lower()
            denied = any(word in fragment for word in (b"operation not permitted", b"eperm", b"eacces"))
            if denied and b"mkdir" in fragment and profile in fragment:
                self.storage_denied = True
            tail = fragment[-512:]

    def _signal(self, sig):
        if self.supervised:
            # The engineering worker's supervisor owns the group and cancels all members.
            self.process.send_signal(sig)
            return
        try:
            os.killpg(self.process.pid, sig)
        except PermissionError:
            self.process.send_signal(sig)
        except ProcessLookupError:
            pass

    def close(self):
        try:
            self._signal(signal.SIGTERM)
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        finally:
            self._signal(signal.SIGKILL)
            self.process.wait()
            self.process.stdin.close()
            self.process.stdout.close()
            self.stderr_reader.join(timeout=1)
            self.process.stderr.close()

    def expires(self):
        return time.time() + self.deadline - time.monotonic()

    def poll_interval(self):
        for request, slot in self.questions.items():
            if slot in self.receipts.values():
                continue
            action = dialogue.take(self.channel, slot)
            if action:
                receipt = self.write_command("extension_ui_response", uiRequestId=request, answerId=slot,
                                             answers=action.get("answers", {}), comment=action.get("answer", ""))
                dialogue.record_event(self.channel, "answer_sent", None)
                self.receipts[receipt] = slot
        return .15 if self.questions else None

    def observe_dialogue(self, frame):
        kind = frame.get("type")
        if kind == "extension_ui_request" and frame.get("method") == "question":
            request = frame.get("id")
            if frame.get("secret") or not self.dispatched or not isinstance(request, str) or not request:
                raise NativeError("invalid_native_question")
            if request not in self.questions:
                slot = dialogue.new_id()
                deadline = self.expires()
                if isinstance(frame.get("deadlineAtMs"), (int, float)):
                    deadline = min(deadline, frame["deadlineAtMs"] / 1000)
                details = dialogue.question_payload(frame)
                details["native_session_id"] = self.native_session_id
                dialogue.offer(self.channel, slot, "question", details, deadline)
                self.questions[request] = slot
            return True
        if kind == "response" and frame.get("id") in self.receipts:
            slot = self.receipts.pop(frame["id"])
            success = frame.get("command") == "extension_ui_response" and frame.get("success") is True
            dialogue.mark(self.channel, slot, "applied" if success else "rejected")
            if not success:
                raise NativeError("native_answer_rejected")
            self.questions = {k: v for k, v in self.questions.items() if v != slot}
        if kind == "question_resolved":
            slot = self.questions.pop(frame.get("id"), None)
            if slot and slot not in self.receipts.values():
                dialogue.mark(self.channel, slot, "closed")
            if frame.get("outcome") in {"timed_out", "cancelled"}:
                raise NativeError("native_question_closed")
        return False

    def frame(self):
        frame = super().frame()
        kind = frame.get("type")
        if self.channel and self.dispatched and kind in {
            "agent_start", "agent_end", "agent_settled", "agent_idle", "turn_start", "turn_end",
            "message_start", "message_update", "message_end", "tool_execution_start", "tool_execution_update",
            "tool_execution_end", "skill_invocation", "extension_ui_request", "question_resolved"
        }:
            now = time.monotonic()
            if not kind.endswith("_update") or now - self.last_activity >= 2:
                tool = frame.get("toolName")
                tool = tool if isinstance(tool, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", tool) else None
                dialogue.record_event(self.channel, kind, tool)
                self.last_activity = now
        if self.dispatched and (self.channel or self.workflow != "direct"):
            if kind == "agent_start":
                self.idle = False
            if kind == "agent_idle" and self.settled:
                self.idle = True
        if self.workflow != "direct" and self.dispatched:
            if kind == "command_invocation" and self.workflow == "goal":
                self.invoked = bool(workflows.command_row([frame["command"]], "goal"))
            if kind == "skill_invocation":
                skills = frame.get("skills", [])
                if len(skills) != 1 or skills[0].get("name") != self.workflow or skills[0].get("path") != self.skill_path:
                    raise NativeError("unexpected_native_skill")
                self.invoked = True
            if kind == "turn_start":
                self.turns += 1
                if self.turns > 12:
                    raise NativeError("native_turn_budget")
            if kind == "provider_required":
                raise NativeError("provider_auth_required")
            if kind == "entry_appended" and frame.get("entry", {}).get("customType") in (
                    "goal-continuation-stopped", "engine-paused"):
                raise NativeError("native_workflow_stopped")
        if self.channel and self.observe_dialogue(frame):
            return frame
        if kind == "extension_ui_request" and frame.get("method") not in {
                "notify", "setStatus", "setWidget", "setTitle", "set_editor_text"}:
            raise NativeError("operator_input_required")
        if kind in {"grant_select_notice", "ui_request_pending", "question", "approval_request"}:
            raise NativeError("operator_input_required")
        if kind == "auto_retry_start":
            raise NativeError("native_retry_requested")
        if kind == "message_end":
            message = frame.get("message") or {}
            if message.get("role") == "assistant" and message.get("stopReason") in {"error", "aborted"}:
                category = (message.get("providerDiagnostic") or {}).get("category")
                if category in {"auth", "rate_limit", "quota", "network", "context_limit",
                                "invalid_request", "provider_unavailable"}:
                    raise NativeError("provider_" + category)
                raise NativeError("provider_turn_failed")
        if not self.engineering and kind == "tool_execution_start":
            raise NativeError("unexpected_auxiliary_tool")
        return frame

    def settled_text(self):
        # Drain open questions and their correlated RPC receipts before exposing an idle turn.
        # An asynchronous answer can start another native turn during this drain.
        while not self.settled or self.questions or self.receipts or ((self.channel or self.workflow != "direct") and not self.idle):
            self.frame()
        return self.result()

    def send(self, prompt, plan=None):
        message = "User request\n\n" + prompt
        if self.workflow != "direct":
            rows = self.command("get_commands").get("commands", [])
            row = workflows.command_row(rows, self.workflow)
            if not row:
                raise NativeError("native_workflow_unavailable")
            self.skill_path = row.get("filePath")
            try:
                message = workflows.invocation(self.workflow, prompt, plan, self.folder)
            except ValueError as exc:
                raise NativeError(str(exc)) from None
        self.dispatched = True
        self.command("prompt", message=message)
        result = self.settled_text()
        if self.workflow != "direct" and not self.invoked:
            raise NativeError("native_invocation_unconfirmed")
        return result

    def converse(self, result):
        for number in range(1, 13):
            slot = dialogue.new_id()
            dialogue.offer(self.channel, slot, "idle", {"text": result[:32000], "turn": number,
                                                       "native_session_id": self.native_session_id,
                                                       "can_resume": number < 12},
                           self.expires())
            while time.monotonic() < self.deadline:
                action = dialogue.take(self.channel, slot)
                if action:
                    break
                time.sleep(.15)
            else:
                raise NativeError("rpc_deadline")
            if action.get("finish"):
                dialogue.mark(self.channel, slot, "applied")
                return result
            if number == 12:
                raise NativeError("native_turn_budget")
            # A continuation is ordinary user input in the same process and checkout.
            self.ended = self.settled = self.failed = self.idle = False
            message = json.dumps({"user_followup": action["message"]}, ensure_ascii=False).replace("$", r"\u0024")
            dialogue.record_event(self.channel, "followup_sent", None)
            self.command("prompt", message="User follow-up\n" + message)
            dialogue.mark(self.channel, slot, "applied")
            result = self.settled_text()



def _mcp_absent(rows):
    """Fail closed: any unreadable row or a builtin mcp command means the overlay did not apply."""
    if not isinstance(rows, list):
        return False
    for row in rows:
        if not isinstance(row, dict):
            return False
        name, info = row.get("name"), row.get("sourceInfo")
        if (not isinstance(name, str) or name == "mcp" or name.startswith("mcp:")
                or isinstance(info, dict) and info.get("path") == "<builtin:mcp>"):
            return False
    return True


def _install_overlay(work):
    """Refuse any existing trust-bearing root entry (symlinks included), then create only .omo/settings.json."""
    root = os.open(work, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name in TRUSTED_ROOT_ENTRIES:
            try:
                os.stat(name, dir_fd=root, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise NativeError("native_overlay_collision")
        os.mkdir(".omo", 0o700, dir_fd=root)
        folder = os.open(".omo", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
        try:
            directory = os.fstat(folder)
            try:
                fd = os.open("settings.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
            except OSError:
                os.rmdir(".omo", dir_fd=root)
                raise
            with os.fdopen(fd, "wb") as out:
                out.write(BLOCK_MCP_SETTINGS)
                settings = os.fstat(out.fileno())
        finally:
            os.close(folder)
        return directory.st_dev, directory.st_ino, settings.st_dev, settings.st_ino
    finally:
        os.close(root)


def _remove_overlay(work, identity):
    """After OmO exits, unlink only our unchanged settings and an emptied .omo; keep and report anything else."""
    root = os.open(work, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            folder = os.open(".omo", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
        except OSError:
            raise NativeError("native_overlay_tampered") from None
        try:
            here = os.fstat(folder)
            if (here.st_dev, here.st_ino) != identity[:2]:
                raise NativeError("native_overlay_tampered")
            try:
                fd = os.open("settings.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
            except OSError:
                raise NativeError("native_overlay_tampered") from None
            with os.fdopen(fd, "rb") as source:
                stat = os.fstat(source.fileno())
                unchanged = ((stat.st_dev, stat.st_ino) == identity[2:] and stat.st_nlink == 1
                             and source.read(len(BLOCK_MCP_SETTINGS) + 1) == BLOCK_MCP_SETTINGS)
            entry = os.stat("settings.json", dir_fd=folder, follow_symlinks=False)
            if not unchanged or (entry.st_dev, entry.st_ino) != identity[2:]:
                raise NativeError("native_overlay_tampered")
            os.unlink("settings.json", dir_fd=folder)
            if os.listdir(folder):
                # New artifacts stay on disk for the controller's scope checks.
                return
        finally:
            os.close(folder)
        os.rmdir(".omo", dir_fd=root)
    finally:
        os.close(root)


def ask(prompt: str, *, cwd: Path, timeout: float = 180, engineering: bool = False, usage=None,
        workflow="direct", plan=None, tool_names=None, supervised=False, route_info=None, channel=None,
        keep_open=False, block_mcp=False) -> str:
    """Run a bounded native session using the installed account and the route OmO selects.

    Engineering callers authorize the named checkout and its project context.
    On OmoChatError(dispatched=True) inspect the checkout before any new request.
    Callers own cross-request deduplication. Each invocation opens a fresh session.
    route_info receives the provider/model OmO reports, when it reports one.
    block_mcp is an operator opt-in for a disposable direct or goal baseline: it adds a controller-owned
    project overlay that disables builtin MCP, trusted with --approve, and refuses to prompt if MCP remains.
    """
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > 1024 * 1024:
        raise OmoChatError("invalid_prompt")
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise OmoChatError("invalid_timeout")
    if (workflow not in workflows.GUIDE or (keep_open and not channel) or
            (not engineering and (workflow != "direct" or tool_names or channel))):
        raise OmoChatError("invalid_workflow")
    if block_mcp and (workflow not in {"direct", "goal"} or plan is not None or keep_open or channel):
        raise OmoChatError("native_block_mcp_unsupported")
    turn = None
    try:
        with tempfile.TemporaryDirectory(prefix="omo-chat-") as empty:
            # Non-engineering turns always run in this new empty directory, never the caller's checkout.
            work = Path(cwd).resolve(strict=True) if engineering else Path(empty)
            if not work.is_dir():
                raise NativeError("invalid_working_directory")
            overlay = _install_overlay(work) if block_mcp else None
            try:
                turn = _AccountTurn(work, timeout, engineering, workflow, tool_names, supervised, channel, block_mcp)
                with turn:
                    if route_info is not None:
                        route_info.update(turn.selected_model)
                    answer = turn.send(prompt, plan)
                    if keep_open:
                        answer = turn.converse(answer)
                    if usage is not None:
                        try:
                            counts = turn.command("get_session_stats").get("tokens")
                            if isinstance(counts, dict):
                                usage.update({key: value for key, value in counts.items() if
                                              key in {"input", "output", "cacheRead", "cacheWrite", "total"}
                                              and type(value) is int and value >= 0})
                        except (OSError, ValueError, NativeError):
                            pass
                return answer
            finally:
                # The turn has closed and waited for the OmO process before this runs.
                if overlay:
                    _remove_overlay(work, overlay)
    except (NativeError, OSError, ValueError, TypeError, AttributeError) as error:
        if isinstance(error, NativeError):
            code = str(error)
        elif isinstance(error, FileNotFoundError):
            code = "native_path_missing"
        elif isinstance(error, PermissionError):
            code = "native_permission_denied"
        else:
            code = "native_runtime_error"
        raise OmoChatError(code, dispatched=bool(turn and turn.dispatched)) from None
