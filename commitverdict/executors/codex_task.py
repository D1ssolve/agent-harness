"""First Codex CLI adapter: one bounded, noninteractive registered job.

Uses Codex's own workspace-write sandbox, not Docker isolation of the agent.
The operator must provision a dedicated authenticated CODEX_HOME and authorize
the task's external context. No user global config or fallback model is loaded.
"""
import json
import math
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from commitverdict.executors.contract import token_counts
from commitverdict.executors.profiles import validate
from commitverdict.executors.native_process import AdapterFailure, stream, task_prompt, private_env, run_registered

USAGE_FIELDS = {"input_tokens": "input", "output_tokens": "output",
                "cached_input_tokens": "cacheRead", "cache_write_input_tokens": "cacheWrite"}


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
    env = private_env()
    env["CODEX_HOME"] = str(Path(spec["home"]).resolve(strict=True))
    return stream(argv, cwd, env, task_prompt(spec, allowed_paths), deadline, events)


def run(snapshot):
    return run_registered(snapshot, invoke)


if __name__ == "__main__":
    sys.exit(run(json.loads(Path(sys.argv[1]).read_text())))
