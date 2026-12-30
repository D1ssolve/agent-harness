"""Registered, explicitly provisioned native Claude and OpenCode CLI executors.

Neither is an OS-level isolation boundary. All candidate mutations must pass
the controller's scope, behavior and review checks. No ambient credentials.
"""
import json
import math
import os
from pathlib import Path
import stat
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from commitverdict.executors.contract import token_counts
from commitverdict.executors.profiles import validate
from commitverdict.executors.native_process import AdapterFailure, stream, task_prompt, private_env, run_registered


def event_object(line):
    try:
        item = json.loads(line)
    except (ValueError, UnicodeError, RecursionError):
        raise AdapterFailure("native_runtime_error", True) from None
    if not isinstance(item, dict) or not isinstance(item.get("type"), str):
        raise AdapterFailure("native_runtime_error", True)
    return item


class ClaudeEvents:
    def __init__(self):
        self.completed = False
        self.failed = False
        self.counts = {}

    def consume(self, line):
        item = event_object(line)
        if item["type"] == "error":
            self.failed = True
        if item["type"] != "result":
            return
        if self.completed:
            raise AdapterFailure("native_runtime_error", True)
        self.completed = True
        self.failed |= item.get("subtype") != "success" or item.get("is_error") is not False
        self.counts = token_counts(item.get("usage"), {"input_tokens":"input", "output_tokens":"output",
                                  "cache_read_input_tokens":"cacheRead", "cache_creation_input_tokens":"cacheWrite"})
        # Anthropic reports uncached input separately. Normalize inclusive input
        # only when every required counter is known; never invent zero.
        if all(k in self.counts for k in ("input","cacheRead","cacheWrite")):
            total_input = sum(self.counts[k] for k in ("input","cacheRead","cacheWrite"))
            if total_input < 2**63:
                self.counts["input"] = total_input
                if "output" in self.counts and total_input + self.counts["output"] < 2**63:
                    self.counts["total"] = total_input + self.counts["output"]
            else:
                self.counts.pop("input")
        else:
            self.counts.pop("input", None)

    def result(self, returncode):
        if returncode or self.failed:
            raise AdapterFailure("provider_turn_failed", True, self.counts)
        if not self.completed:
            raise AdapterFailure("rpc_eof", True, self.counts)
        return self.counts


class OpenCodeEvents:
    def __init__(self):
        self.completed = False
        self.failed = False
        self.counts = {}
        self.seen = set()
        self.missing = set()

    def consume(self, line):
        item = event_object(line)
        if item["type"] == "error":
            self.failed = True
        if self.completed and item["type"] in ("step_start","step_finish"):
            raise AdapterFailure("native_runtime_error", True)
        if item["type"] != "step_finish":
            return
        part = item.get("part")
        if (not isinstance(part, dict) or part.get("type") != "step-finish"
                or not isinstance(part.get("id"), str) or not part["id"] or part["id"] in self.seen):
            raise AdapterFailure("native_runtime_error", True)
        self.seen.add(part["id"])
        reason = part.get("reason")
        if reason not in ("tool-calls","stop"):
            self.failed = True
        self.completed = reason == "stop"
        usage = part.get("tokens")
        step = token_counts(usage, {"input":"input","output":"output","total":"total"})
        if isinstance(usage, dict):
            step.update(token_counts(usage.get("cache"), {"read":"cacheRead","write":"cacheWrite"}))
        # Do not report partial sums as total usage if any step omitted a field.
        for key in ("input","output","cacheRead","cacheWrite","total"):
            if key not in step or self.counts.get(key,0) + step.get(key,0) >= 2**63:
                self.missing.add(key)
                self.counts.pop(key,None)
            elif key not in self.missing:
                self.counts[key] = self.counts.get(key,0) + step[key]

    def result(self, returncode):
        if returncode or self.failed:
            raise AdapterFailure("provider_turn_failed", True, self.counts)
        if not self.completed:
            raise AdapterFailure("rpc_eof", True, self.counts)
        return self.counts


def private_api_key(home):
    """Explicit operator-provisioned key, never copied into argv or receipts."""
    try:
        fd = os.open(home / "api-key", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("private_api_key_required")
            raw = f.read(4097)
        key = raw.decode().strip()
        if not key or len(raw)>4096 or any(c.isspace() or not c.isascii() or ord(c)<33 for c in key):
            raise ValueError("private_api_key_required")
        return key
    except (OSError, UnicodeError, ValueError):
        raise AdapterFailure("provider_auth_required") from None


def command(spec,cwd,config,paths):
    validate(spec)
    home = Path(spec["home"]).resolve(strict=True)
    cwd = cwd.resolve(strict=True)
    if home == cwd or home in cwd.parents or cwd in home.parents:
        raise ValueError("executor_home_overlaps_checkout")
    env = private_env()
    if spec["kind"] == "claude-cli":
        for entry in (".claude",".mcp.json","CLAUDE.md"):
            if os.path.lexists(cwd / entry):
                raise ValueError("executor_project_config_not_supported")
        env["CLAUDE_CONFIG_DIR"] = str(config)
        env["ANTHROPIC_API_KEY"] = private_api_key(home)
        tools = "Read,Edit,Write,Glob,Grep"
        return ([spec["binary"],"--bare","-p","--output-format","stream-json","--verbose",
                 "--no-session-persistence","--strict-mcp-config","--mcp-config",'{"mcpServers":{}}',
                 "--tools",tools,"--allowedTools",tools,"--permission-mode","dontAsk",
                 "--model",spec["model"]],env,ClaudeEvents())
    if spec["kind"] != "opencode-cli" or not all(spec["model"].split("/",1)) or "/" not in spec["model"]:
        raise ValueError("invalid_executor_model")
    if any(any(c in p for c in "*?[]{}\\") or any(ord(c)<32 for c in p) for p in paths):
        raise ValueError("executor_scope_not_literal")
    for entry in (".opencode","opencode.json","opencode.jsonc"):
        if os.path.lexists(cwd / entry):
            raise ValueError("executor_project_config_not_supported")
    # Global config is generated per run; only the operator's dedicated data
    # directory is reused for authentication. Never attach to the daily server.
    env.update(XDG_CONFIG_HOME=str(config),XDG_DATA_HOME=str(home),
               XDG_STATE_HOME=str(config/"state"),XDG_CACHE_HOME=str(config/"cache"),
               OPENCODE_DISABLE_PROJECT_CONFIG="1")
    folder=config/"opencode"; folder.mkdir(mode=0o700)
    permissions=[{"action":"*","resource":"*","effect":"deny"}]
    permissions.extend({"action":a,"resource":"*","effect":"allow"} for a in ("read","glob","grep"))
    permissions.extend({"action":"edit","resource":p,"effect":"allow"} for p in paths)
    settings = {"permissions":permissions,
        "agents":{"commitverdict-bounded":{"mode":"primary","permissions":permissions}}}
    if spec["allow_cloud_context"] is False:
        # Only the explicitly configured loopback provider is eligible.
        # Do not inherit cloud credentials or store the key in JSON.
        env["COMMITVERDICT_OMLX_API_KEY"] = private_api_key(home)
        model_id = spec["model"].split("/", 1)[1]
        settings.update({"enabled_providers":["omlx"],"update":"disable",
            "model":spec["model"],"small_model":spec["model"],
            "providers":{"omlx":{"name":"Local oMLX",
                "package":"@opencode/ai/providers/openai-compatible",
                "settings":{"baseURL":spec["local_endpoint"],"apiKey":"{env:COMMITVERDICT_OMLX_API_KEY}"},
                "models":{model_id:{"modelID":model_id,"capabilities":{"tools":True,
                    "input":["text"],"output":["text"]},
                    "limit":{"context":spec["context_tokens"],"output":spec["output_tokens"]}}}}}})
    (folder/"opencode.json").write_text(json.dumps(settings))
    return ([spec["binary"],"--standalone","run","--archived","--format","json","--agent","commitverdict-bounded","--model",spec["model"]],
            env,OpenCodeEvents())


def invoke(spec,cwd,deadline,paths):
    import time
    if not math.isfinite(deadline) or deadline<=time.time():
        raise AdapterFailure("rpc_deadline")
    with tempfile.TemporaryDirectory(prefix="native-cli-") as tmp:
        argv,env,events=command(spec,cwd,Path(tmp),paths)
        return stream(argv,cwd,env,task_prompt(spec,paths),deadline,events)


def run(snapshot):
    return run_registered(snapshot, invoke)


if __name__=="__main__":
    sys.exit(run(json.loads(Path(sys.argv[1]).read_text())))
