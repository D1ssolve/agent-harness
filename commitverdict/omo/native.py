"""Classic OmO RPC. The model sees an explicit brief, never a project checkout."""
from __future__ import annotations

import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import time
import uuid


class NativeError(Exception):
    pass


class Native:
    def __init__(self, folder: Path, *, model=None, binary=None, seconds=45, session=None):
        self.folder = folder.resolve()
        self.model = model
        self.binary = binary or shutil.which("omo")
        if not self.binary:
            raise NativeError("omo_missing")
        self.session = str(uuid.UUID(session)) if session else None
        self.deadline = time.monotonic() + seconds
        self.buffer = bytearray()
        self.ended = self.settled = self.failed = False

    def __enter__(self):
        home = self.folder / "home"
        agent = home / ".omo" / "agent"
        work = self.folder / "empty"
        temp = self.folder / "tmp"
        for p in [agent, work, temp]:
            p.mkdir(mode=0o700, parents=True, exist_ok=True)
        env = dict(HOME=str(home), OMO_CODING_AGENT_DIR=str(agent), TMPDIR=str(temp),
                   PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", PI_OFFLINE="1", PI_TELEMETRY="0")
        args = [self.binary, "--offline", "--mode", "rpc", "--no-tools", "--no-approve",
                "--permission-preset", "read-only", "--no-context-files", "--no-skills", "--no-extensions", "--no-prompt-templates",
                "--no-model-fallback", "--no-recommended-models", "--omo-senpi-model-profile-disabled",
                "--omo-senpi-builtin-mcps-disabled", "--omo-senpi-telemetry-disabled"]
        if self.model:
            provider = {"baseUrl": self.model["url"], "api": "openai-completions",
                        "apiKey": "local-placeholder", "models": [{"id": self.model["id"]}]}
            if "cost" in self.model:
                provider["models"][0]["cost"] = self.model["cost"]
            if self.model.get("key_file"):
                # Resolved only by the trusted controller, never exposed as an RPC argument.
                provider["apiKey"] = {"$env": "COMMITVERDICT_INFERENCE_KEY"}
                env["COMMITVERDICT_INFERENCE_KEY"] = Path(self.model["key_file"]).read_text().strip()
            (agent / "models.json").write_text(json.dumps({"providers": {"commitverdict": provider}}))
            args += ["--provider", "commitverdict", "--model", self.model["id"]]
        args += ["--session-id", self.session] if self.session else ["--no-session"]
        self.process = subprocess.Popen(args, env=env, cwd=work, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            info = self.command("get_protocol_info")
            if info.get("protocolVersion") != 1 or info.get("mode") != "classic":
                raise NativeError("unsupported_rpc")
            self.info = info
            return self
        except BaseException:
            self.close()
            raise

    def close(self):
        try:
            self.process.terminate()
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        finally:
            self.process.stdin.close()
            self.process.stdout.close()

    def __exit__(self, *_):
        self.close()

    def poll_interval(self):
        return None

    def frame(self):
        while True:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise NativeError("rpc_deadline")
            newline = self.buffer.find(b"\n")
            if newline >= 0:
                data = self.buffer[:newline]
                del self.buffer[:newline + 1]
                event = json.loads(data)
                kind = event.get("type")
                if kind == "agent_start":
                    self.ended = self.settled = False
                elif kind == "agent_end":
                    self.ended = True
                    self.failed = bool(event.get("failure") or event.get("aborted") or event.get("willRetry"))
                elif kind == "agent_settled":
                    self.settled = True
                return event
            if len(self.buffer) > 8 * 1024 * 1024:
                raise NativeError("rpc_frame_limit")
            interval = self.poll_interval()
            if not select.select([self.process.stdout], [], [], left if interval is None else min(left, interval))[0]:
                continue
            chunk = os.read(self.process.stdout.fileno(), 65536)
            if not chunk:
                raise NativeError("rpc_eof")
            self.buffer.extend(chunk)

    def write_command(self, kind, **fields):
        key = uuid.uuid4().hex
        payload = json.dumps(dict(type=kind, id=key, **fields)).encode() + b"\n"
        # A blocked pipe must obey the same deadline as its response.
        fd = self.process.stdin.fileno()
        os.set_blocking(fd, False)
        while payload:
            left = self.deadline - time.monotonic()
            if left <= 0 or not select.select([], [fd], [], left)[1]:
                raise NativeError("rpc_deadline")
            payload = payload[os.write(fd, payload):]
        return key

    def command(self, kind, **fields):
        key = self.write_command(kind, **fields)
        while True:
            frame = self.frame()
            if frame.get("type") == "response" and frame.get("id") == key:
                if frame.get("command") != kind or frame.get("success") is not True:
                    raise NativeError("rpc_rejected_" + kind)
                return frame.get("data") or {}

    def status(self):
        return self.command("get_state")

    def cancel(self):
        return self.command("abort")

    def _check_route(self):
        if not self.model:
            raise NativeError("route_required")
        state = self.status()
        if state.get("effectivePermissionPreset") != "read-only" or state.get("permissionPresetStatus") != "applied":
            raise NativeError("invalid_permission_preset")
        if self.command("get_project_trust").get("projectTrusted") is not False:
            raise NativeError("unexpected_project_trust")
        actual = state.get("model") or {}
        if (actual.get("provider"), actual.get("id")) != ("commitverdict", self.model["id"]):
            raise NativeError("model_mismatch")

    def start(self, brief):
        self._check_route()
        self.ended = self.failed = self.settled = False
        return self.command("prompt", message=brief)

    def resume(self):
        self._check_route()
        self.ended = self.failed = self.settled = False
        return self.command("resume_session", unlessStopped=True)

    def result(self):
        while not self.settled:
            self.frame()
        if not self.ended or self.failed:
            raise NativeError("turn_failed")
        result = self.command("get_last_assistant_text").get("text")
        if not isinstance(result, str) or not result.strip():
            raise NativeError("empty_answer")
        return result

    def prompt(self, brief):
        self.start(brief)
        return self.result()
