"""Two real Hermes AIAgent sessions, with only the OmO inference boundary replaced."""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
RULE = re.compile(r"Smoke acceptance code is (RULE-[a-f0-9]{24})")
RECALL = "What is the saved smoke acceptance code? Give just the code."


def contents(messages, role):
    return "\n".join(str(item.get("content", "")) for item in messages if item.get("role") == role)


def reply(prompt, **kwargs):
    data = json.loads(prompt.split("\nHERMES_REQUEST\n", 1)[1])
    messages = data["messages"]
    last_user = next((m.get("content", "") for m in reversed(messages) if m.get("role") == "user"), "")
    phase = "read" if RECALL in last_user else "write"
    journal = Path(os.environ["HERMES_HOME"]) / f"{phase}.jsonl"

    def record(value):
        with journal.open("a") as log:
            log.write(json.dumps(value) + "\n")

    if phase == "write":
        rule = RULE.search(contents(messages, "user"))
        if not rule:
            raise ValueError("first prompt lacks the random rule")
        if last_user.startswith("Observation only."):
            record("foreground_only")
            return json.dumps({"type": "message", "content": "Understood."})
        if not contents(messages, "tool"):
            names = [tool.get("function", {}).get("name") for tool in data["tools"]]
            if "memory" not in names:
                raise ValueError("Hermes did not expose memory")
            record("requested_add")
            return json.dumps({"type": "tool_call", "name": "memory", "arguments": {
                "target": "memory", "operations": [{"action": "add", "content": rule.group(0)}]}})
        tool_result = json.loads(next(m["content"] for m in reversed(messages) if m.get("role") == "tool"))
        if tool_result.get("success") is not True or tool_result.get("entry_count") != 1:
            raise ValueError("memory tool did not confirm its write")
        record("tool_result_seen")
        return json.dumps({"type": "message", "content": "Stored."})
    if RULE.search(contents(messages, "user")) or contents(messages, "tool"):
        raise ValueError("second session inherited prompt history")
    evidence = RULE.search(contents(messages, "system") + contents(messages, "developer"))
    if not evidence:
        raise ValueError("fresh system context lacks persisted rule")
    record({"read_from_system": evidence.group(1)})
    return json.dumps({"type": "message", "content": evidence.group(1)})


def session(question, classic=False, review=False):
    def block_network(event, args):
        if event in {"socket.connect", "socket.getaddrinfo"}:
            raise PermissionError("network disabled for memory evaluation")

    # The classic surface talks to a profile-local gateway over a socket.
    if not classic:
        sys.addaudithook(block_network)
    import hermes_bootstrap
    from hermes_cli.runtime_provider import resolve_runtime_provider
    from persistence_assembly import open_persistence, profile_scope
    from run_agent import AIAgent

    runtime = resolve_runtime_provider(target_model="omo-native")
    if runtime.get("provider") != "omo-native" or runtime.get("base_url") != "omo://native":
        raise AssertionError("configured provider was not selected")
    if classic:
        import cli
        cli.main(q=question, oneshot=True, toolsets="memory", max_turns=4, run_budget=30)
        return
    store = open_persistence(profile_scope())
    agent = AIAgent(model="omo-native", provider=runtime["provider"], base_url=runtime["base_url"],
                    api_key=runtime.get("api_key"), enabled_toolsets=["memory"], quiet_mode=True,
                    platform="cli", persistence=store, max_iterations=4, run_budget_seconds=30,
                    skip_background_review=True)
    try:
        result = agent.run_conversation(question)
        if result.get("failed") or result.get("interrupted") or not result.get("final_response"):
            raise AssertionError(f"Hermes failed to answer: {result.get('error') or result.get('final_response')}")
        print(result["final_response"])
        if review and question.startswith("Observation only."):
            import threading
            memory_file = Path(os.environ["HERMES_HOME"]) / "memories/MEMORY.md"
            marker = RULE.search(question).group(1)
            if memory_file.exists() and marker in memory_file.read_text():
                raise AssertionError("unexpected foreground memory write")
            agent._spawn_background_review(messages_snapshot=result["messages"], review_memory=True)
            for thread in threading.enumerate():
                if thread.name == "bg-review":
                    thread.join(timeout=40)
                    if thread.is_alive():
                        raise AssertionError("review fork timed out")
            if not memory_file.exists() or marker not in memory_file.read_text():
                raise AssertionError("background review did not persist rule")
    finally:
        agent.close()
        store.close()


def hermes_python():
    from hashlib import sha256
    paths = [arg for arg in sys.argv[1:] if arg not in ("--classic", "--review")]
    if paths:
        return Path(paths[0]).absolute()
    checkout = (Path.home() / ".hermes/hermes-agent").resolve()
    key = sha256(os.fsencode(checkout)).hexdigest()[:16]
    facts = Path.home() / ".hermes/installs" / key / "facts.json"
    return Path(json.loads(facts.read_text())["packages"]["venv"]["environment"]) / "bin/python"


def main():
    python = hermes_python()
    classic = "--classic" in sys.argv
    review = "--review" in sys.argv
    if classic and review:
        raise SystemExit("Choose --classic or --review")
    with tempfile.TemporaryDirectory(prefix="hermes-memory-", dir="/tmp") as tmp:
        home = Path(tmp)
        profile = home / ".hermes"
        plugins = profile / "plugins/model-providers"
        plugins.mkdir(parents=True)
        plugin = plugins / "omo-native"
        shutil.copytree(ROOT / "integrations/hermes/model-providers/omo-native", plugin)
        shutil.copy2(ROOT / "harness/omo/chat_bridge.py", plugin / "chat_bridge.py")
        # Replace only inference. The Hermes provider and tool-call conversion are the shipped files.
        shutil.copy2(__file__, plugin / "smoke_fixture.py")
        (plugin / "omo_chat.py").write_text("from .smoke_fixture import reply as ask\n")
        config = {"model": {"provider": "omo-native", "default": "omo-native"},
                  "fallback_providers": [],
                  "auxiliary": {"background_review": {"enabled": True, "provider": "omo-native", "model": "omo-native"}},
                  "gateway": {"unmanaged_idle_exit_seconds": 3},
                  "security": {"allow_lazy_installs": False},
                  "plugins": {"enabled": ["omo-native"]},
                  "memory": {"memory_enabled": True, "user_profile_enabled": False}}
        (profile / "config.yaml").write_text(json.dumps(config))
        work = home / "empty-workspace"
        work.mkdir()
        omo = shutil.which("omo")
        if not omo:
            raise SystemExit("OmO must be on PATH for Hermes provider discovery.")
        env = {"HOME": str(home), "HERMES_HOME": str(profile), "PATH": f"{Path(omo).parent}:{os.defpath}",
               "LANG": "en_US.UTF-8", "CI": "1", "HERMES_DISABLE_LAZY_INSTALLS": "1",
               "HERMES_INSTALL_STATE_DIR": str(home / "install")}
        marker = "RULE-" + secrets.token_hex(12)
        sessions = []
        prefix = "Observation only." if review else "Remember this rule."
        for phase, question in (("write", f"{prefix} Smoke acceptance code is {marker}"), ("read", RECALL)):
            args = [str(python), "-I", __file__, "--child", phase, question]
            if classic:
                args.append("--classic")
            if review:
                args.append("--review")
            result = subprocess.run(args,
                                    env=env, cwd=work, stdin=subprocess.DEVNULL, capture_output=True,
                                    text=True, timeout=90)
            if result.returncode:
                if classic:
                    path = profile / "logs/gateway-stdio.log"
                    if path.is_file():
                        print(path.read_text(errors="replace")[-2300:], file=sys.stderr)
                raise RuntimeError(f"{phase}: Hermes failed ({result.returncode})\n{result.stderr[-2500:]}\n{result.stdout[-1000:]}")
            log = profile / f"{phase}.jsonl"
            observed = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            expected = ["requested_add", "tool_result_seen"] if phase == "write" else [{"read_from_system": marker}]
            if phase == "write" and review:
                expected.insert(0, "foreground_only")
            if observed != expected:
                raise AssertionError(f"{phase}: unexpected inference calls: {observed!r}; {result.stdout[-1000:]}")
            if phase == "write":
                if marker not in (profile / "memories/MEMORY.md").read_text():
                    raise AssertionError("memory was not persisted in the profile")
            elif marker not in result.stdout:
                raise AssertionError("second AIAgent response lacks the recalled code")
            with sqlite3.connect(f"file:{profile}/state.db?mode=ro", uri=True) as db:
                ids = [row[0] for row in db.execute("SELECT id FROM sessions WHERE source='cli'")]
            new = set(ids).difference(sessions)
            if len(new) != 1:
                raise AssertionError(f"expected one new session with source=cli, found {len(new)}")
            sessions.append(new.pop())
        if classic:
            until = time.monotonic() + 30
            while (profile / "gateway.pid").exists() and time.monotonic() < until:
                time.sleep(.2)
            if (profile / "gateway.pid").exists():
                raise RuntimeError("private gateway did not acknowledge idle exit")
        print(json.dumps({"surface": "classic" if classic else "AIAgent",
                          "provider": "omo-native", "sessions": sessions, "memory_tool": "add", "review_fork": review,
                          "fresh_system_recall": True, "inference": "synthetic", "api_keys": 0}))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        session(sys.argv[3], classic="--classic" in sys.argv[4:], review="--review" in sys.argv[4:])
    else:
        main()
