"""Run a bounded engineering turn directly in a user-selected checkout."""
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from commitverdict.controller import loop, worktree_state
from commitverdict.workspace import binding


# Gate tools come only from these trusted locations, never from the caller's PATH.
GATE_PATH = os.defpath + ":/opt/homebrew/bin:/usr/local/bin:/usr/local/share/dotnet"


def gates(root):
    def gate(name, executable, *args):
        binary = shutil.which(executable, path=GATE_PATH)
        if not binary:
            raise ValueError("missing_" + executable)
        return loop.Gate(name, (binary, *args))

    checks = [gate("unstaged-whitespace", "git", "diff", "--no-ext-diff", "--check"),
              gate("staged-whitespace", "git", "diff", "--no-ext-diff", "--cached", "--check")]
    if (root / "go.mod").is_file():
        checks.extend([gate("go-build", "go", "build", "-o", os.devnull, "./..."), gate("go-test", "go", "test", "./...")])
    for pattern in ("*.slnx", "*.sln", "*.csproj"):
        targets = sorted(root.glob(pattern))
        if targets:
            for target in targets:
                checks.extend([gate("dotnet-build/" + target.name, "dotnet", "build", "--no-restore", str(target)),
                               gate("dotnet-test/" + target.name, "dotnet", "test", str(target), "--no-build")])
            break
    return checks


def run(folder, spec):
    tree = Path(spec["root"])
    work = folder / "run"
    work.mkdir(mode=0o700)
    for name in ("home", "tmp", "scratch"):
        (work / name).mkdir(mode=0o700)
    now = time.time()
    state = dict(status="running", attempt=1, reason="", events=[], started=now, deadline=now + 1200,
                 base="", worktree=str(tree), commit=None, checks={}, cancel_file=str(folder / "cancel"),
                 metering=dict(dispatches=0, cost_reports=0, observed_cost=None, observed_tokens={},
                               token_reports={}))
    loop._event(work, state, "worktree_start")
    with (folder.parent / ".worktree.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return loop._finish(work, state, "failed", "worktree_busy")
        try:
            if binding(tree) != spec:
                raise ValueError("worktree_changed")
            state["base"] = loop._git(work, tree, "rev-parse", "HEAD").decode().strip()
            cmd = loop.Route("omo-native", (sys.executable, "-I", str(Path(__file__).with_name("native_task.py")),
                                           str(folder / "native-task.json")))
            verdict = loop._execute(work, lock.fileno(), state, cmd, tree, "executor", 900)
            if verdict == "pass":
                expected = worktree_state.fingerprint(work, tree, state["deadline"])
                state["verification_input_sha256"] = expected
                for check in gates(tree):
                    if binding(tree) != spec:
                        raise ValueError("worktree_changed")
                    verdict = loop._execute(work, lock.fileno(), state, check, tree, "gate", 300,
                                            extra_env={"GOPROXY": "off", "GOTOOLCHAIN": "local"})
                    state["checks"][check.name] = verdict
                    if verdict not in {"cancelled", "timeout", "budget"}:
                        if binding(tree) != spec:
                            raise ValueError("worktree_changed")
                        if worktree_state.fingerprint(work, tree, state["deadline"]) != expected:
                            raise ValueError("worktree_changed_during_checks")
                    if verdict != "pass":
                        break
        except ValueError as error:
            verdict = str(error)
        except (loop.BudgetExpired, subprocess.TimeoutExpired):
            verdict = "time_budget"
        except (OSError, subprocess.CalledProcessError):
            verdict = "worktree_verification_unavailable"
        if loop._cancelled(work, state):
            verdict = "cancelled"
        if verdict != "pass":
            return loop._finish(work, state, "cancelled" if verdict == "cancelled" else "failed", verdict)
        state["checked_sha256"] = expected
        return loop._finish(work, state, "checked", "worktree_checks_passed")
