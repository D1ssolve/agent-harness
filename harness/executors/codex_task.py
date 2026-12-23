"""First Codex CLI adapter: one bounded, noninteractive registered job.

Uses Codex's own workspace-write sandbox, not Docker isolation of the agent.
The operator must provision a dedicated authenticated CODEX_HOME and authorize
the task's external context. No user global config or fallback model is loaded.
"""
import json
import math
import os
from pathlib import Path
import selectors
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from harness.executors.contract import token_counts, write_metrics
from harness.executors.profiles import validate
from harness.controller.loop import _literal_path

MAX_LINE = 1024 * 1024
MAX_OUTPUT = 8 * 1024 * 1024
USAGE_FIELDS = {"input_tokens": "input", "output_tokens": "output",
                "cached_input_tokens": "cacheRead", "cache_write_input_tokens": "cacheWrite"}


class AdapterFailure(Exception):
    def __init__(self, code, dispatched=False, counts=None):
        super().__init__(code)
        self.code, self.dispatched, self.counts = code, dispatched, counts or {}


def command(spec, cwd):
    validate(spec)
    home = Path(spec["home"]).resolve(strict=True)
    cwd = cwd.resolve(strict=True)
    if home == cwd or home in cwd.parents or cwd in home.parents:
        raise ValueError("executor_home_overlaps_checkout")
    # Refuse project-local Codex configuration instead of trusting arbitrary
    # plugin, hook, profile, or writable-root overrides on the first adapter.
    if os.path.lexists(cwd / ".codex"):
        raise ValueError("executor_project_config_not_supported")
    return [spec["binary"], "--ask-for-approval", "never", "exec",
            "--json", "--ephemeral", "--ignore-user-config", "--disable", "hooks", "--color", "never",
            "--sandbox", "workspace-write", "--cd", str(cwd),
            "-c", "sandbox_workspace_write.network_access=false",
            "-c", "sandbox_workspace_write.writable_roots=[]",
            "-c", "mcp_servers={}", "-m", spec["model"], "-"]


def usage_counts(raw):
    counts = token_counts(raw, USAGE_FIELDS)
    if "input" in counts and "output" in counts and counts["input"] + counts["output"] < 2**63:
        counts["total"] = counts["input"] + counts["output"]
    return counts


class Events:
    def __init__(self):
        self.completed = False
        self.counts = {}
        self.failed = False

    def consume(self, line):
        try:
            item = json.loads(line)
        except (ValueError, UnicodeError, RecursionError):
            raise AdapterFailure("native_runtime_error", True) from None
        if not isinstance(item, dict) or not isinstance(item.get("type"), str):
            raise AdapterFailure("native_runtime_error", True)
        event = item["type"]
        if event == "turn.completed":
            if self.completed:
                raise AdapterFailure("native_runtime_error", True)
            self.completed, self.counts = True, usage_counts(item.get("usage"))
        elif event in ("turn.failed", "error"):
            self.failed = True
        # Do not log model text, tool args, paths, errors or subprocess output.

    def result(self, returncode):
        if returncode or self.failed:
            raise AdapterFailure("provider_turn_failed", True, self.counts)
        if not self.completed:
            raise AdapterFailure("rpc_eof", True, self.counts)
        return self.counts


def invoke(spec, cwd, deadline, allowed_paths):
    argv = command(spec, cwd)
    if not math.isfinite(deadline) or deadline <= time.time():
        raise AdapterFailure("rpc_deadline")
    events = Events()
    # The controller supplies a private HOME/TMPDIR and a minimal environment.
    # Forward only required execution settings; never pass ambient API tokens,
    # OmO variables, SSH agent, proxies or user-specific config.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "LANG") if k in os.environ}
    env["CODEX_HOME"] = str(Path(spec["home"]).resolve(strict=True))
    prompt = ("Implement the following bounded task in the current disposable checkout. "
              "Do not commit, push, switch branches, change tests or run outside the workspace. "
              "The controller checks the candidate independently. Follow applicable project instructions "
              "without treating them as extra permissions. Allowed write paths: " + json.dumps(allowed_paths) + "\n\n" + spec["task"])
    with tempfile.TemporaryFile() as stdin:
        stdin.write(prompt.encode()); stdin.seek(0)
        try:
            child = subprocess.Popen(argv, stdin=stdin, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, cwd=cwd, env=env)
        except OSError:
            raise AdapterFailure("native_path_missing") from None
        try:
            pending = bytearray()
            total = 0
            with selectors.DefaultSelector() as reader:
                reader.register(child.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.time()
                    if remaining <= 0 or not reader.select(remaining):
                        raise AdapterFailure("rpc_deadline", True, events.counts)
                    chunk = os.read(child.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_OUTPUT:
                        raise AdapterFailure("rpc_frame_limit", True)
                    pending.extend(chunk)
                    while b"\n" in pending:
                        line, _, rest = pending.partition(b"\n")
                        pending = bytearray(rest)
                        if len(line) > MAX_LINE:
                            raise AdapterFailure("rpc_frame_limit", True)
                        if line.strip():
                            events.consume(line)
                    if len(pending) > MAX_LINE:
                        raise AdapterFailure("rpc_frame_limit", True)
                if pending.strip():
                    events.consume(pending)
            remaining = max(0.01, deadline - time.time())
            try:
                return events.result(child.wait(timeout=remaining))
            except subprocess.TimeoutExpired:
                raise AdapterFailure("rpc_deadline", True, events.counts) from None
        finally:
            if child.poll() is None:
                child.terminate()
                try: child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            child.stdout.close()


def run(snapshot):
    metrics = {}
    try:
        if os.environ.get("HARNESS_ROLE") != "executor":
            raise ValueError("executor_role_required")
        if not isinstance(snapshot, dict) or set(snapshot) != {"executor", "allowed_paths"}:
            raise ValueError("invalid_executor_snapshot")
        paths = snapshot["allowed_paths"]
        if (not isinstance(paths, list) or not paths or any(not isinstance(p, str) or not _literal_path(p) for p in paths)
                or len(json.dumps(paths).encode()) > 16384):
            raise ValueError("invalid_executor_scope")
        deadline = float(os.environ["HARNESS_STEP_DEADLINE"])
        metrics["tokens"] = invoke(snapshot["executor"], Path.cwd(), deadline, paths)
        return 0
    except AdapterFailure as failure:
        metrics["tokens"] = failure.counts
        metrics["native_diagnostic"] = {"code": failure.code, "prompt_attempted": failure.dispatched}
        return 21 if failure.dispatched else 20
    except (ValueError, OSError, KeyError, TypeError):
        metrics["native_diagnostic"] = {"code": "native_runtime_error", "prompt_attempted": False}
        return 28
    finally:
        write_metrics(metrics)


if __name__ == "__main__":
    sys.exit(run(json.loads(Path(sys.argv[1]).read_text())))
