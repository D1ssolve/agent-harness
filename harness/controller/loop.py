"""Bounded local evaluation of trusted programs in a disposable clone (POSIX)."""
from __future__ import annotations

import dataclasses
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import stat
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

if __name__ != "__main__":
    # The standalone step supervisor (python -I loop.py) only launches already prepared argv.
    from harness.controller import isolation


@dataclasses.dataclass(frozen=True)
class Gate:
    name: str
    argv: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class ConditionalGate:
    gate: Gate
    paths: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Route:
    name: str
    argv: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Policy:
    routes: tuple[Route, ...]
    gates: tuple[Gate, ...]
    reviewer: Gate
    allowed_paths: tuple[str, ...]
    max_attempts: int = 3
    total_seconds: float = 300
    step_seconds: float = 60
    max_cost_usd: float | None = None
    conditional_gates: tuple[ConditionalGate, ...] = ()
    isolation: str = "none"
    runtimes: tuple[str, ...] = ()


def _literal_path(path):
    parts = Path(path).parts
    return (bool(parts) and not Path(path).is_absolute() and '..' not in parts
            and '.git' not in Path(path.lower()).parts and str(Path(path)) == path)


def _validate(p: Policy):
    if not p.routes or not p.gates or not p.allowed_paths:
        raise ValueError("routes, gates and allowed_paths must be nonempty")
    if type(p.max_attempts) is not int or p.max_attempts < 1:
        raise ValueError("invalid attempt limit")
    for limit in (p.total_seconds, p.step_seconds):
        if not math.isfinite(limit) or limit <= 0:
            raise ValueError("invalid deadline")
    if p.max_cost_usd is not None and (
        type(p.max_cost_usd) not in (int, float) or not math.isfinite(p.max_cost_usd) or p.max_cost_usd < 0
    ):
        raise ValueError("invalid cost budget")
    isolation.check_mode(p.isolation, p.runtimes)
    for path in p.allowed_paths:
        if not _literal_path(path):
            raise ValueError("allowed_paths must contain literal relative filenames")
    names = {gate.name for gate in (*p.gates, p.reviewer)}
    for rule in p.conditional_gates:
        if not rule.paths or not set(rule.paths).issubset(p.allowed_paths):
            raise ValueError("conditional gate paths must name allowed files")
        if rule.gate.name in names:
            raise ValueError("conditional gate names must be unique")
        names.add(rule.gate.name)
    for cmd in (*p.routes, *p.gates, *(rule.gate for rule in p.conditional_gates), p.reviewer):
        if not cmd.name or not cmd.argv or not Path(cmd.argv[0]).is_absolute():
            raise ValueError("commands require a name and absolute executable")


def _env(folder: Path):
    return {"PATH": os.defpath + ":/opt/homebrew/bin:/usr/local/bin",
            "HOME": str(folder / "home"), "TMPDIR": str(folder / "tmp"),
            "LANG": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_LITERAL_PATHSPECS": "1"}


class BudgetExpired(Exception):
    pass


class CostStop(Exception):
    pass


def _admit(state, limit):
    if limit is None:
        return
    m = state["metering"]
    if m["dispatches"] != m["cost_reports"]:
        raise CostStop("cost_unknown")
    if (m["observed_cost"] or 0) >= limit:
        raise CostStop("cost_budget")


def _git(folder, cwd, *args, cleanup=False):
    timeout = 30
    if not cleanup and (folder / "state.json").exists():
        left = status(folder)["deadline"] - time.time()
        if left <= 0:
            raise BudgetExpired
        timeout = min(timeout, left)
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Local harness",
         "-c", "user.email=harness@localhost", *map(str, args)], cwd=cwd, env=_env(folder),
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=timeout,
    ).stdout


def status(run_dir: Path):
    return json.loads((Path(run_dir) / "state.json").read_text())


def cancel(run_dir: Path):
    state = status(run_dir)
    if state["status"] == "running":
        (Path(run_dir) / "cancel.request").touch(mode=0o600)


def _markers(folder, state):
    paths = [folder / "cancel.request"]
    if state.get("cancel_file"):
        paths.append(Path(state["cancel_file"]))
    return paths


def _cancelled(folder, state):
    return any(path.exists() for path in _markers(folder, state))


def _event(folder, state, stage, **details):
    state["events"].append(dict(time=time.time(), stage=stage, attempt=state["attempt"], **details))
    with tempfile.NamedTemporaryFile("w", dir=folder, delete=False) as out:
        json.dump(state, out, separators=(",", ":"), allow_nan=False)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, folder / "state.json")


def _supervise(spec):
    """The independent supervisor holds the run lock even if its caller dies."""
    limit = time.monotonic() + max(0, spec["deadline"] - time.time())
    p = subprocess.Popen(spec["argv"], cwd=spec["cwd"], env=spec["env"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        while True:
            if any(Path(path).exists() for path in spec["markers"]):
                return "cancelled"
            if time.monotonic() >= limit:
                return "timeout"
            code = p.poll()
            if code is not None:
                return "pass" if code == 0 else f"exit_{code}"
            time.sleep(0.05)
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.wait()


_REVIEW_FINDINGS = ("none", "correctness", "scope", "test_coverage", "performance")
_RETRYABLE_NATIVE = frozenset({
    "provider_rate_limit", "provider_network", "provider_provider_unavailable", "rpc_eof", "rpc_deadline",
})


def check_feedback(value):
    """Allow only compact check identifiers and controller-defined findings."""
    if not isinstance(value, dict):
        return None
    stage, name, result = (value.get(key) for key in ("stage", "check", "result"))
    if (stage not in ("gate", "review") or not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", name)
            or not isinstance(result, str) or not re.fullmatch(r"exit_[1-9][0-9]{0,2}", result)):
        return None
    feedback = {"stage": stage, "check": name, "result": result}
    if stage == "review":
        finding = value.get("finding")
        if finding not in _REVIEW_FINDINGS[1:]:
            return None
        feedback["finding"] = finding
    return feedback


_REVIEW_SEVERITIES = ("low", "medium", "high", "critical")
_REVIEW_DETAIL = ("category", "severity", "file", "line", "explanation", "candidate_sha")


def review_detail(value):
    """Validate the shape of a rejection; review_location() then checks it against the candidate."""
    if not isinstance(value, dict) or set(value) != set(_REVIEW_DETAIL):
        return None
    path, line, explanation, sha = (value[key] for key in ("file", "line", "explanation", "candidate_sha"))
    if (value["category"] not in _REVIEW_FINDINGS[1:] or value["severity"] not in _REVIEW_SEVERITIES
            or not isinstance(path, str) or not 0 < len(path) <= 255 or not path.isprintable()
            or not _literal_path(path) or type(line) is not int or not 0 < line < 2**31
            or not isinstance(explanation, str) or not 0 < len(explanation) <= 240
            or not explanation.isprintable() or explanation.strip() != explanation
            or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha)):
        return None
    return {key: value[key] for key in _REVIEW_DETAIL}


def review_location(git, base, detail):
    """Accept only an existing line of a regular file that the candidate changed from base."""
    sha, path = detail["candidate_sha"], os.fsencode(detail["file"])
    if path not in git("diff", "--no-ext-diff", "--name-only", "--no-renames", "-z", base, sha).split(b"\0"):
        return False
    meta, _, name = git("ls-tree", "-z", sha, "--", detail["file"]).partition(b"\t")
    fields = meta.split()
    if name != path + b"\0" or len(fields) != 3 or fields[0] not in (b"100644", b"100755") or fields[1] != b"blob":
        return False
    text = git("cat-file", "blob", fields[2].decode())
    return detail["line"] <= text.count(b"\n") + (bool(text) and not text.endswith(b"\n"))


def _stop_reason(state):
    # A persisted native result also fences resume if the controller died before rollback.
    events = [e for e in state["events"] if e["attempt"] == state["attempt"]]
    for event in reversed(events):
        diagnostic = (event.get("metrics") or {}).get("native_diagnostic")
        if diagnostic and diagnostic["code"] not in _RETRYABLE_NATIVE:
            return "native_stop/" + diagnostic["code"]
    rollbacks = [e for e in state["events"] if e["stage"] == "rollback"]
    if len(rollbacks) >= 2:
        previous, latest = rollbacks[-2:]
        feedback = latest.get("feedback")
        if (feedback and latest["attempt"] == state["attempt"] == previous["attempt"] + 1
                and feedback == previous.get("feedback")):
            return "repeated_failure/" + latest["reason"]
    return None


TOKEN_FIELDS = ("input", "output", "cacheRead", "cacheWrite", "total")

# Protocol/adapter classifications only. Never retain arbitrary error strings.
_NATIVE_ERROR_CODES = frozenset({
    "omo_missing", "native_home_missing", "unsafe_working_directory",
    "native_default_model_missing", "unsupported_rpc", "unsupported_dialogue_rpc",
    "native_model_mismatch", "operator_input_required", "unsafe_permission_preset",
    "native_profile_write_denied", "native_workflow_unavailable",
    "native_invocation_unconfirmed", "native_turn_budget", "native_workflow_stopped",
    "native_plan_missing", "native_answer_rejected", "native_question_closed",
    "invalid_native_question", "unexpected_native_skill", "unexpected_auxiliary_tool",
    "native_retry_requested", "rpc_eof", "rpc_deadline", "rpc_frame_limit",
    "rpc_rejected_prompt", "provider_auth_required", "provider_auth", "provider_quota",
    "provider_rate_limit", "provider_network", "provider_context_limit",
    "provider_invalid_request", "provider_provider_unavailable", "provider_turn_failed",
    "native_path_missing", "native_permission_denied", "native_runtime_error",
    "native_unknown_error",
})


def native_diagnostic(value):
    if not isinstance(value, dict):
        return None
    code, dispatched = value.get("code"), value.get("prompt_attempted")
    if not isinstance(code, str) or code not in _NATIVE_ERROR_CODES or type(dispatched) is not bool:
        return None
    return {"code": code, "prompt_attempted": dispatched}



def _metrics(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return {}
            raw = stream.read(8193)
        if len(raw) > 8192:
            return {}
        data = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    tokens = data.get("tokens")
    counts = {k: v for k, v in tokens.items()
              if k in TOKEN_FIELDS and type(v) is int and 0 <= v < 2**63} if isinstance(tokens, dict) else {}
    result = {"tokens": counts} if counts else {}
    cost = data.get("cost")
    if type(cost) in (int, float) and 0 <= cost < 10**15 and math.isfinite(cost):
        result["cost"] = cost
    finding = data.get("review_finding")
    if "review_detail" in data:
        # A malformed or inconsistent location invalidates the whole finding.
        detail = review_detail(data["review_detail"])
        if detail is not None and detail["category"] == finding:
            result["review_finding"], result["review_detail"] = finding, detail
    elif finding in _REVIEW_FINDINGS:
        result["review_finding"] = finding
    diagnostic = native_diagnostic(data.get("native_diagnostic"))
    if diagnostic is not None:
        result["native_diagnostic"] = diagnostic
    route = data.get("route")
    if isinstance(route, dict) and all(isinstance(route.get(k), str) and
            re.fullmatch(r"[a-zA-Z0-9_./:@+-]{1,160}", route[k]) for k in ("provider", "model")):
        result["route"] = {k: route[k] for k in ("provider", "model")}
    return result


def _account(state, metrics):
    m = state["metering"]
    for k, v in metrics.get("tokens", {}).items():
        m["observed_tokens"][k] = m["observed_tokens"].get(k, 0) + v
        m["token_reports"][k] = m["token_reports"].get(k, 0) + 1
    if "cost" in metrics:
        m["cost_reports"] += 1
        m["observed_cost"] = (m["observed_cost"] or 0) + metrics["cost"]
    state["cost"] = m["observed_cost"] if m["cost_reports"] == m["dispatches"] else None
    state["usage"] = {k: v for k, v in m["observed_tokens"].items()
                      if m["token_reports"][k] == m["dispatches"]} or None


def _execute(folder, lock, state, cmd, cwd, role, seconds, *, jail=None, extra_env=None, candidate=None):
    if _cancelled(folder, state):
        return "cancelled"
    if time.time() >= state["deadline"]:
        return "budget"
    started = time.monotonic()
    deadline = min(time.time() + seconds, state["deadline"])
    metered = role in ("executor", "review")
    if metered:
        state["metering"]["dispatches"] += 1
        _account(state, {})
    _event(folder, state, role, name=cmd.name)
    with tempfile.TemporaryDirectory(dir=folder / "scratch") as sandbox:
        private = Path(sandbox)
        (private / "home").mkdir(mode=0o700)
        (private / "tmp").mkdir(mode=0o700)
        inside = Path(isolation.STEP) if jail else private
        env = _env(inside)
        if extra_env:
            env.update(extra_env)
        env.update(HARNESS_ATTEMPT=str(state["attempt"]), HARNESS_FEEDBACK=state["reason"],
                   HARNESS_STEP_DEADLINE=str(deadline), HARNESS_ROLE=role, HARNESS_BASE=state["base"], HARNESS_ROUTE=cmd.name)
        if role == "executor" and state["events"]:
            last = next((e for e in reversed(state["events"]) if e["stage"] == "rollback"), {})
            if last.get("attempt") == state["attempt"] - 1 and last.get("feedback"):
                env["HARNESS_CHECK_FEEDBACK"] = json.dumps(last["feedback"])
        if role == "review":
            evidence = [{"name": e["name"], "result": e["result"], "elapsed_seconds": e["elapsed_seconds"]}
                        for e in state["events"] if e["stage"] == "gate_result" and e["attempt"] == state["attempt"]]
            evidence_path = private / "gate-results.json"
            evidence_path.write_text(json.dumps(evidence))
            env["HARNESS_GATE_RESULTS"] = str(inside / evidence_path.name)
        metrics_path = private / "metrics.json"
        if metered:
            env["HARNESS_METRICS_FILE"] = str(inside / metrics_path.name)
        argv = isolation.command(*jail, cmd.argv, cwd, private) if jail else cmd.argv
        spec = dict(argv=argv, env=env, cwd=str(cwd), markers=list(map(str, _markers(folder, state))),
                    deadline=deadline)
        result = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), "_supervise"],
                                input=json.dumps(spec), capture_output=True, text=True,
                                pass_fds=(lock,), env=_env(folder))
        verdict = result.stdout.strip() if result.returncode == 0 else "launch_error"
        metrics = _metrics(metrics_path) if metered else {}
        if verdict == "pass":
            metrics.pop("native_diagnostic", None)
    if metered:
        _account(state, metrics)
    if role == "review":
        detail = metrics.pop("review_detail", None)
        if verdict != "pass" and detail is not None:
            # Bind the reported location to the commit this controller built, not the reviewer's claim.
            if detail["candidate_sha"] == candidate and review_location(
                    lambda *args: _git(folder, folder / "clone", *args), state["base"], detail):
                metrics["review_detail"] = detail
            else:
                metrics.pop("review_finding", None)
    if role == "review" and "review_finding" in metrics:
        state["review_finding"] = metrics["review_finding"]
    _event(folder, state, role + "_result", name=cmd.name, result=verdict,
           metrics=metrics or None, elapsed_seconds=round(time.monotonic() - started, 3))
    return verdict


def _recover(folder, state):
    clone = folder / "clone"
    for candidate in state["allocated"]:
        if not re.fullmatch(r"(attempt-\d+|check-\d+-\d+|accepted-\d+)", candidate):
            raise ValueError("invalid allocated worktree name")
        path = folder / candidate
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            try:
                _git(folder, clone, "worktree", "remove", "--force", path, cleanup=True)
            except subprocess.CalledProcessError:
                registered = _git(folder, clone, "worktree", "list", "--porcelain", "-z", cleanup=True)
                if os.fsencode("worktree " + str(path)) in registered.split(b"\0"):
                    raise
                # A crash before git registered this controller-owned directory.
                shutil.rmtree(path)
    if clone.exists():
        _git(folder, clone, "worktree", "prune", "--expire", "now", cleanup=True)
    state["allocated"] = []


def _tree(folder, state, name, revision):
    state["allocated"].append(name)
    _event(folder, state, "allocate", directory=name)
    path = folder / name
    _git(folder, folder / "clone", "worktree", "add", "--detach", path, revision)
    return path


def _candidate(folder, tree, state, allowed):
    if _git(folder, tree, "rev-parse", "HEAD").decode().strip() != state["base"]:
        return None, "executor_changed_head"
    _git(folder, tree, "add", "-A")
    changed = _git(folder, tree, "diff", "--cached", "--name-only", "--no-renames", "-z")
    names = {os.fsdecode(x) for x in changed.split(b"\0") if x}
    if not names:
        return None, "empty_candidate"
    if names.difference(allowed):
        return None, "scope_violation"
    # Reject new symlinks and submodules in candidate files.
    for entry in _git(folder, tree, "ls-files", "--stage", "-z", "--", *allowed).split(b"\0"):
        if entry and entry.split(b" ", 1)[0] not in (b"100644", b"100755"):
            return None, "unsupported_file_type"
    _git(folder, tree, "commit", "-qm", f"Candidate {state['attempt']}")
    return _git(folder, tree, "rev-parse", "HEAD").decode().strip(), "pass"


def _receipt(state, policy):
    """Summarize controller observations without copying commands, logs or task text."""
    attempts = {}
    positions = {}
    plan = ([("gate", gate.name) for gate in policy.gates]
            + [("gate", rule.gate.name) for rule in policy.conditional_gates]
            + [("review", policy.reviewer.name)])
    for number in range(1, state["attempt"] + 1):
        route = policy.routes[min(number - 1, len(policy.routes) - 1)].name
        attempts[number] = dict(attempt=number, candidate_sha=None, executor=dict(name=route, result="not_run"),
                                checks=[dict(role=role, name=name, result="not_run") for role, name in plan])
        positions[number] = 0
    for event in state["events"]:
        number, stage = event["attempt"], event["stage"]
        if number not in attempts:
            continue
        attempt = attempts[number]
        if stage == "candidate":
            attempt["candidate_sha"] = event["sha"]
        elif stage in ("executor", "executor_result"):
            attempt["executor"]["result"] = event.get("result", "no_result")
            diagnostic = native_diagnostic((event.get("metrics") or {}).get("native_diagnostic"))
            if stage == "executor_result" and event.get("result") != "pass" and diagnostic is not None:
                attempt["executor"]["native_diagnostic"] = diagnostic
        elif stage in ("gate", "review", "gate_result", "review_result", "gate_skipped"):
            check = attempt["checks"][positions[number]]
            check["result"] = event.get("result", "no_result")
            if stage.endswith("_result") or stage == "gate_skipped":
                diagnostic = native_diagnostic((event.get("metrics") or {}).get("native_diagnostic"))
                if stage == "review_result" and event.get("result") != "pass":
                    if diagnostic is not None:
                        check["native_diagnostic"] = diagnostic
                    detail = review_detail((event.get("metrics") or {}).get("review_detail"))
                    if detail is not None and detail["candidate_sha"] == attempt["candidate_sha"]:
                        check["finding"] = detail
                positions[number] += 1
        elif stage == "rollback":
            attempt["rollback_reason"] = event["reason"]
            if event.get("feedback"):
                attempt["check_feedback"] = event["feedback"]
    result = dict(version=1, decision=state["status"], reason=state["reason"], base_sha=state["base"],
                  accepted_sha=state["commit"], policy_sha256=state["policy"], attempts=list(attempts.values()))
    if policy.isolation != "none":
        result["isolation"] = policy.isolation
    if state.get("task_contract") is not None:
        result["task_contract"] = {
            **state["task_contract"], "allowed_paths": list(policy.allowed_paths),
            "gates": [gate.name for gate in policy.gates],
            "conditional_gates": [{"name": rule.gate.name, "paths": list(rule.paths)}
                                  for rule in policy.conditional_gates],
            "reviewer": policy.reviewer.name,
            "budget": {"max_attempts": policy.max_attempts, "step_seconds": policy.step_seconds,
                       "total_seconds": policy.total_seconds, "max_cost_usd": policy.max_cost_usd},
        }
    return result


def _finish(folder, state, outcome, reason, *, policy=None):
    state.update(status=outcome, reason=reason, elapsed_seconds=time.time()-state["started"])
    if policy is not None:
        state["verification_receipt"] = _receipt(state, policy)
    _event(folder, state, outcome, reason=reason)
    return state


def _run(repo, folder, p, lock, cancel_file, contract, runtimes):
    settings = dataclasses.asdict(p)
    if p.isolation == "none":
        settings.pop("isolation")
        settings.pop("runtimes")  # Legacy profiles keep their original fingerprints.
    # Preserve fingerprints of jobs provisioned before metered admission was added.
    if p.max_cost_usd is None:
        settings.pop("max_cost_usd")
    if not p.conditional_gates:
        settings.pop("conditional_gates")  # Preserve original provisioned policy fingerprints.
    fingerprint = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
    state_file = folder / "state.json"
    clone = folder / "clone"
    if not state_file.exists():
        if any(folder.iterdir()):
            raise ValueError("new run requires an empty directory")
        base = _git(folder, repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
        now = time.time()
        state = dict(status="running", reason="", attempt=0, events=[], allocated=[],
                     repo=str(repo), policy=fingerprint, base=base, escalations=0, cancel_file=cancel_file,
                     worktree=None, commit=None, started=now, deadline=now+p.total_seconds,
                     usage=None, cost=None, metering=dict(dispatches=0, cost_reports=0,
                     observed_cost=None, observed_tokens={}, token_reports={}))
        if contract is not None:
            state["task_contract"] = contract
        _event(folder, state, "queued")
    else:
        state = status(folder)
        if (state["repo"] != str(repo) or state["policy"] != fingerprint or state.get("cancel_file") != cancel_file
                or state.get("task_contract") != contract):
            raise ValueError("resume requires the original repository and policy")
        if state["status"] != "running":
            return state
        if state["allocated"]:
            _recover(folder, state)
            state["reason"] = "interrupted"
            _event(folder, state, "recovered")
    (folder / "home").mkdir(mode=0o700, exist_ok=True)
    (folder / "tmp").mkdir(mode=0o700, exist_ok=True)
    scratch = folder / "scratch"
    if scratch.exists():
        # The supervisor inherits this run's flock, so it has exited before resume.
        shutil.rmtree(scratch)
    scratch.mkdir(mode=0o700)
    if _cancelled(folder, state):
        return _finish(folder, state, "cancelled", "cancelled", policy=p)
    if stop := _stop_reason(state):
        return _finish(folder, state, "exhausted", stop, policy=p)
    jail = None
    if p.isolation != "none":
        try:
            jail = (isolation.locate(p.isolation), runtimes)
        except isolation.Unavailable as exc:
            # Requested confinement is never replaced by bare execution.
            return _finish(folder, state, "failed", "isolation_unavailable/" + str(exc), policy=p)
    if not clone.exists():
        # Clone into a fresh staging directory. Only the completed copy becomes visible.
        with tempfile.TemporaryDirectory(dir=scratch) as staging:
            temporary = Path(staging) / "clone"
            _git(folder, folder, "clone", "--no-local", "--no-checkout", repo, temporary)
            _git(folder, temporary, "remote", "remove", "origin")
            temporary.rename(clone)

    while state["attempt"] < p.max_attempts:
        if _cancelled(folder, state):
            return _finish(folder, state, "cancelled", "cancelled", policy=p)
        if time.time() >= state["deadline"]:
            return _finish(folder, state, "exhausted", "time_budget", policy=p)
        _admit(state, p.max_cost_usd)
        index = min(state["attempt"], len(p.routes)-1)
        state["attempt"] += 1
        if index and index == state["attempt"] - 1:
            state["escalations"] += 1
        tree = _tree(folder, state, f"attempt-{state['attempt']}", state["base"])
        route = p.routes[index]
        feedback = None
        verdict = _execute(folder, lock, state, route, tree, "executor", p.step_seconds, jail=jail)
        if verdict == "pass":
            commit, verdict = _candidate(folder, tree, state, p.allowed_paths)
        if verdict == "pass":
            _event(folder, state, "candidate", sha=commit)
            # Route by the controller's committed diff, not the task text or worker metadata.
            matched = set()
            if p.conditional_gates:
                raw = _git(folder, clone, "diff", "--no-ext-diff", "--name-only", "--no-renames",
                           "-z", state["base"], commit)
                matched = {os.fsdecode(name) for name in raw.split(b"\0") if name}
                if not matched.issubset(p.allowed_paths):
                    _recover(folder, state)
                    _event(folder, state, "rollback", reason="scope_violation")
                    return _finish(folder, state, "exhausted", "scope_violation", policy=p)
            checks = ([("gate", gate, True) for gate in p.gates]
                      + [("gate", rule.gate, not matched.isdisjoint(rule.paths)) for rule in p.conditional_gates]
                      + [("review", p.reviewer, True)])
            for i, (role, check, required) in enumerate(checks):
                if not required:
                    _event(folder, state, "gate_skipped", name=check.name, result="not_applicable")
                    continue
                if role == "review":
                    _admit(state, p.max_cost_usd)
                inspect = _tree(folder, state, f"check-{state['attempt']}-{i}", commit)
                verdict = _execute(folder, lock, state, check, inspect, role, p.step_seconds,
                                   jail=jail, candidate=commit)
                _git(folder, clone, "worktree", "remove", "--force", inspect)
                if verdict != "pass":
                    event = state["events"][-1]
                    feedback = check_feedback(dict(stage=role, check=check.name, result=verdict,
                        finding=(event.get("metrics") or {}).get("review_finding")))
                    verdict = f"{role}/{check.name}/{verdict}"
                    break
        if _cancelled(folder, state):
            verdict = "cancelled"
        elif time.time() >= state["deadline"]:
            verdict = "time_budget"
        if verdict == "pass":
            # Only expose a clean checkout of precisely the commit independently checked.
            artifact = _tree(folder, state, f"accepted-{state['attempt']}", commit)
            _git(folder, clone, "worktree", "remove", "--force", tree)
            if _cancelled(folder, state):
                _recover(folder, state)
                return _finish(folder, state, "cancelled", "cancelled", policy=p)
            if time.time() >= state["deadline"]:
                raise BudgetExpired
            state.update(worktree=str(artifact), commit=commit)
            return _finish(folder, state, "accepted", "checks_passed", policy=p)
        state["reason"] = verdict
        _event(folder, state, "rollback", reason=verdict, **({"feedback": feedback} if feedback else {}))
        _recover(folder, state)
        if verdict in ("cancelled", "time_budget"):
            return _finish(folder, state, "cancelled" if verdict == "cancelled" else "exhausted", verdict, policy=p)
        if stop := _stop_reason(state):
            return _finish(folder, state, "exhausted", stop, policy=p)
    return _finish(folder, state, "exhausted", "attempt_budget/" + state["reason"], policy=p)


def run(repo: Path, run_dir: Path, policy: Policy, *, cancel_file: Path | None = None, contract: dict | None = None):
    """Start or resume. Supply a trusted repo root and a private directory outside it."""
    _validate(policy)
    repo, folder = Path(repo).resolve(strict=True), Path(run_dir).resolve()
    if folder == repo or repo in folder.parents or folder in repo.parents:
        raise ValueError("repository and state directory must be disjoint")
    runtimes = ()
    if policy.isolation != "none":
        runtimes = isolation.mounts(policy.runtimes, (repo, folder, folder.parent, Path(__file__).resolve().parents[2]))
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            return _run(repo, folder, policy, lock, str(Path(cancel_file).resolve()) if cancel_file else None,
                        contract, runtimes)
        except (BudgetExpired, CostStop, subprocess.SubprocessError) as exc:
            if not (folder / "state.json").exists():
                raise
            state = status(folder)
            _recover(folder, state)
            if isinstance(exc, CostStop):
                return _finish(folder, state, "exhausted", str(exc), policy=policy)
            if isinstance(exc, BudgetExpired) or time.time() >= state["deadline"]:
                return _finish(folder, state, "exhausted", "time_budget", policy=policy)
            return _finish(folder, state, "failed", "git_error/" + type(exc).__name__, policy=policy)
    finally:
        os.close(lock)


if __name__ == "__main__" and sys.argv[1:] == ["_supervise"]:
    print(_supervise(json.load(sys.stdin)))
