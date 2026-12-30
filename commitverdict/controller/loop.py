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
    from commitverdict import verification
    from commitverdict.controller import isolation, docker_workspace
    from commitverdict.omo import docker_runner, go_test_evidence, contract_evidence
    from commitverdict.omo.hermes_budget import HermesBudget, HermesBudgetStop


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
    native_proposal_only: bool = False
    # Opt-in total-token admission per metered role, e.g. {"executor": 200000, "review": 50000}.
    max_tokens_by_role: dict = dataclasses.field(default_factory=dict)
    shared_hermes_budget: dict | None = None
    docker_verifier: dict | None = None
    verification: dict | None = None
    external: dict | None = None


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
    limits = p.max_tokens_by_role
    if (not isinstance(limits, dict) or not set(limits) <= set(_TOKEN_ROLES)
            or any(type(v) is not int or not 0 <= v < 2**63 for v in limits.values())):
        raise ValueError("invalid token budget")
    shared = p.shared_hermes_budget
    if shared is not None and (not isinstance(shared, dict) or set(shared) != {"path", "limit"}
            or type(shared["limit"]) is not int or not 0 <= shared["limit"] < 10**15
            or not isinstance(shared["path"], str) or not Path(shared["path"]).is_absolute()
            or Path(shared["path"]).name != "provider-budget.sqlite3"):
        raise ValueError("invalid shared Hermes budget")
    verification.validate(p)
    if p.external is not None:
        ext = p.external
        if (not isinstance(ext, dict) or p.verification is None or p.max_attempts != 1
                or p.native_proposal_only or set(ext) not in ({"base", "candidate"}, {"base", "patch_sha256"})
                or not all(isinstance(x, str) and verification.SHA.fullmatch(x) for x in ext.values())
                or ("patch_sha256" in ext and len(ext["patch_sha256"]) != 64)):
            raise ValueError("invalid_external_candidate")
    isolation.check_mode(p.isolation, p.runtimes)
    if type(p.native_proposal_only) is not bool or (p.native_proposal_only and p.isolation != "docker"):
        raise ValueError("native proposal mode requires docker isolation")
    docker = p.docker_verifier
    if p.isolation == "docker":
        if (not isinstance(docker, dict)
                or not {"context", "image_id"} <= set(docker) <= {"context", "image_id", "exec_tmpfs_mib", "go_tests", "contract_tests"}
                or not isinstance(docker["context"], str) or not docker_runner.CONTEXT.fullmatch(docker["context"])
                or not isinstance(docker["image_id"], str) or not docker_runner.IMAGE.fullmatch(docker["image_id"])):
            raise ValueError("docker isolation requires a pinned local verifier")
        if "exec_tmpfs_mib" in docker and (type(docker["exec_tmpfs_mib"]) is not int
                or not 64 <= docker["exec_tmpfs_mib"] <= 768):
            raise ValueError("invalid executable tmpfs")
        targets = docker.get("go_tests", {})
        commands = {g.name: g for g in (*p.gates, *(r.gate for r in p.conditional_gates))}
        if not isinstance(targets, dict) or any(name not in commands or not go_test_evidence.valid_target(target)
                for name, target in targets.items()):
            raise ValueError("invalid Go test evidence target")
        custom = docker.get("contract_tests", {})
        if (not isinstance(custom, dict) or set(custom).intersection(targets)
                or any(name not in commands or not contract_evidence.valid_target(target)
                       for name, target in custom.items())):
            raise ValueError("invalid adapter test evidence target")
        # Named evidence is produced by an operator-owned adapter in the image,
        # never by an executable placed in the candidate or writable scratch.
        for name in set(targets) | set(custom):
            argv = commands[name].argv
            exe = Path(argv[0]) if argv and isinstance(argv[0], str) else None
            if (exe is None or not exe.is_absolute() or ".." in exe.parts
                    or exe.parts[1:2] in (("work",), ("step",), ("tmp",), ("proc",),
                                         ("dev",), ("run",), ("stage",), ("state",))):
                raise ValueError("named_evidence_requires_image_executable")
        for name, target in targets.items():
            argv = commands[name].argv
            if (len(argv) < 5 or Path(argv[0]).name != "go" or argv[1] != "test"
                    or "-json" not in argv or "-count=1" not in argv
                    or "-run" not in argv or argv.index("-run") + 1 >= len(argv)
                    or argv[argv.index("-run") + 1] != "^" + target["test"] + "$"):
                raise ValueError("Go test evidence requires explicit uncached named JSON tests")
    elif docker is not None:
        raise ValueError("docker verifier requires docker isolation")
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


_TOKEN_ROLES = ("executor", "review")


def _admit_tokens(state, limits, role):
    """Gate the next dispatch of role on its own persisted, explicitly reported tokens.total."""
    if role not in limits:
        return
    report = _metering_by_role(state["events"])[role]
    # A missing, partial or interrupted report of this role leaves its spend unknown.
    if report["token_reports"]["total"] != report["dispatches"]:
        raise CostStop("token_unknown/" + role)
    spent = report["usage"]["total"] if report["dispatches"] else 0
    if spent >= limits[role]:
        raise CostStop("token_budget/" + role)


def _git(folder, cwd, *args, cleanup=False):
    timeout = 30
    if not cleanup and (folder / "state.json").exists():
        left = status(folder)["deadline"] - time.time()
        if left <= 0:
            raise BudgetExpired
        timeout = min(timeout, left)
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Local CommitVerdict",
         "-c", "user.email=commitverdict@localhost", *map(str, args)], cwd=cwd, env=_env(folder),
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
            or not isinstance(result, str) or (result != "docker_test_failed"
                and not re.fullmatch(r"exit_[1-9][0-9]{0,2}", result))):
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


REVIEW_DIFF_BYTES = 128000
PROPOSAL_FILE_BYTES = 64 * 1024
PROPOSAL_TOTAL_BYTES = 256 * 1024
PROPOSAL_RESPONSE_BYTES = 1024 * 1024


def _unique_keys(pairs):
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("duplicate key")
    return dict(pairs)


def proposal_replacements(text, base):
    """Validate a model proposal: exactly one JSON object mapping changed base files to complete UTF-8 text.

    Keys must be a nonempty subset of base. There is no way to create, delete or change a file mode.
    """
    if not isinstance(text, str) or len(text.encode("utf-8", "surrogatepass")) > PROPOSAL_RESPONSE_BYTES:
        raise ValueError("proposal_too_large")
    try:
        value = json.loads(text, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        raise ValueError("proposal_malformed") from None
    if not isinstance(value, dict) or not value:
        raise ValueError("proposal_malformed")
    if not set(value).issubset(base):
        raise ValueError("proposal_out_of_scope")
    total = 0
    for path, content in value.items():
        if not isinstance(content, str):
            raise ValueError("proposal_malformed")
        try:
            size = len(content.encode("utf-8"))
        except UnicodeEncodeError:
            raise ValueError("proposal_malformed") from None
        total += size
        if size > PROPOSAL_FILE_BYTES or total > PROPOSAL_TOTAL_BYTES:
            raise ValueError("proposal_too_large")
        if content == base[path]:
            raise ValueError("proposal_no_op")
    return value


def _proposal_context(folder, base, paths):
    """Read each allowlisted path as an exact regular UTF-8 blob of the pinned base commit."""
    clone, files, total = folder / "clone", {}, 0
    for path in paths:
        meta, _, name = _git(folder, clone, "ls-tree", "-z", "--full-tree", base, "--", path).partition(b"\t")
        fields = meta.split()
        # Symlinks (120000), submodules (160000), trees and missing paths are refused.
        if (name != os.fsencode(path) + b"\0" or len(fields) != 3
                or fields[0] not in (b"100644", b"100755") or fields[1] != b"blob"):
            raise ValueError("unsupported_base_file")
        size = int(_git(folder, clone, "cat-file", "-s", fields[2].decode()))
        total += size
        if size > PROPOSAL_FILE_BYTES or total > PROPOSAL_TOTAL_BYTES:
            raise ValueError("base_file_too_large")
        try:
            files[path] = _git(folder, clone, "cat-file", "blob", fields[2].decode()).decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("base_file_not_utf8") from None
    return files


def _apply_proposal(tree, raw, context):
    """Write validated full-file replacements into the controller's attempt worktree. Never execute them."""
    if raw is None:
        return "proposal_missing"
    try:
        replacements = proposal_replacements(raw.decode("utf-8"), context)
    except ValueError:
        return "proposal_rejected"
    targets = [tree / path for path in replacements]
    if not all(stat.S_ISREG(os.lstat(target).st_mode) for target in targets):
        return "unsupported_file_type"
    for target, text in zip(targets, replacements.values()):
        with os.fdopen(os.open(target, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW), "wb") as out:
            out.write(text.encode("utf-8"))
    return "pass"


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



def _read_bounded(path, limit):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return None
            raw = stream.read(limit + 1)
    except OSError:
        return None
    return raw if len(raw) <= limit else None


def _metrics(path):
    raw = _read_bounded(path, 8192)
    try:
        data = json.loads(raw) if raw is not None else None
    except (ValueError, RecursionError):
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


_ADAPTER = Path(__file__).resolve().with_name("native_task.py")
_ADAPTER_ROUTES = {"executor": "omo-native-direct", "review": "omo-diff-review"}


def _native_adapter(folder, cmd, role):
    """Exact identity of this run's controller-owned adapter in its role; never a name or prefix alone."""
    return (cmd.name == _ADAPTER_ROUTES.get(role) and tuple(cmd.argv) ==
            (sys.executable, "-I", str(_ADAPTER), str(folder.parent / "native-task.json")))


def _proposal_setup(folder, state, p):
    """Recognize this run's proposal adapter and read the approved base files before any dispatch."""
    raw = _read_bounded(folder.parent / "native-task.json", 1024 * 1024)
    try:
        spec = json.loads(raw) if raw is not None else None
    except (ValueError, RecursionError):
        spec = None
    if (not isinstance(spec, dict) or spec.get("proposal_only") is not True or spec.get("workflow") != "direct"
            or spec.get("interactive") or "worktree_binding" in spec or spec.get("files") != list(p.allowed_paths)
            or not all(_native_adapter(folder, route, "executor") for route in p.routes)):
        raise ValueError("native_adapter_mismatch")
    context = _proposal_context(folder, state["base"], p.allowed_paths)
    return {"context": context, "payload": json.dumps(context, ensure_ascii=False).encode(),
            "reviewer_outside": _native_adapter(folder, p.reviewer, "review")}


def _execute(folder, lock, state, cmd, cwd, role, seconds, *, docker=None, allowed=(), external=False, extra_env=None, candidate=None, native=None, metrics_sink=None):
    """Run one step. native, only for the exact adapter, runs it unconfined in a private empty cwd
    with controller-written inputs ({env: (filename, bytes)}) and an optional bounded output file."""
    if native is not None and not _native_adapter(folder, cmd, role):
        raise ValueError("native_adapter_mismatch")
    if _cancelled(folder, state):
        return "cancelled"
    if time.time() >= state["deadline"]:
        return "budget"
    started = time.monotonic()
    deadline = min(time.time() + seconds, state["deadline"])
    metered = role in ("executor", "review") and not external
    if metered:
        state["metering"]["dispatches"] += 1
        _account(state, {})
    _event(folder, state, role, name=cmd.name)
    with tempfile.TemporaryDirectory(dir=folder / "scratch") as sandbox:
        root = Path(sandbox)
        confined = docker is not None and native is None
        private = root / "step" if confined else root
        if confined:
            private.mkdir(mode=0o700)
        (private / "home").mkdir(mode=0o700)
        (private / "tmp").mkdir(mode=0o700)
        inside = Path("/step") if confined else private
        env = _env(inside)
        if extra_env:
            env.update(extra_env)
        env.update(COMMITVERDICT_ATTEMPT=str(state["attempt"]), COMMITVERDICT_FEEDBACK=state["reason"],
                   COMMITVERDICT_STEP_DEADLINE=str(deadline), COMMITVERDICT_ROLE=role, COMMITVERDICT_BASE=state["base"], COMMITVERDICT_ROUTE=cmd.name)
        if role == "executor" and state["events"]:
            if state.get("counterexamples"):
                env["COMMITVERDICT_COUNTEREXAMPLES"] = json.dumps(state["counterexamples"][-12:])
            last = next((e for e in reversed(state["events"]) if e["stage"] == "rollback"), {})
            if last.get("attempt") == state["attempt"] - 1 and last.get("feedback"):
                env["COMMITVERDICT_CHECK_FEEDBACK"] = json.dumps(last["feedback"])
        if role == "review":
            evidence = [{"name": e["name"], "result": e["result"], "elapsed_seconds": e["elapsed_seconds"]}
                        for e in state["events"] if e["stage"] == "gate_result" and e["attempt"] == state["attempt"]]
            evidence_path = private / "gate-results.json"
            evidence_path.write_text(json.dumps(evidence))
            env["COMMITVERDICT_GATE_RESULTS"] = str(inside / evidence_path.name)
        metrics_path = private / "metrics.json"
        if metered:
            env["COMMITVERDICT_METRICS_FILE"] = str(inside / metrics_path.name)
        if native is not None:
            for variable, (filename, data) in native.get("inputs", {}).items():
                (private / filename).write_bytes(data)
                env[variable] = str(private / filename)
            if "output" in native:
                env[native["output"][0]] = str(private / native["output"][1])
        if confined:
            # A worker writes only a disposable copy. All check/review snapshots are
            # read-only; build scratch and bounded evidence live in /step or /tmp.
            verdict = "launch_error"
            try:
                docker_workspace.copy_checkout(cwd, root / "work")
                remaining = deadline - time.time()
                if remaining < 1:
                    verdict = "timeout"
                else:
                    env.pop("PATH", None)  # The operator-pinned image owns the toolchain.
                    env["TMPDIR"] = "/tmp"  # Keep the existing bounded noexec default unless opted in.
                    options = {k: docker[k] for k in ("context", "image_id", "exec_tmpfs_mib") if k in docker}
                    result = docker_runner.supervised(root, lock_fd=lock, markers=_markers(folder, state),
                        **options, argv=cmd.argv, timeout=min(90, int(remaining)),
                        readonly_work=role != "executor", step_env=env)
                    target = docker.get("go_tests", {}).get(cmd.name) if role == "gate" else None
                    custom = docker.get("contract_tests", {}).get(cmd.name) if role == "gate" else None
                    if _cancelled(folder, state):
                        verdict = "cancelled"
                    elif time.time() >= deadline:
                        verdict = "timeout"
                    elif target:
                        verdict = go_test_evidence.classify(result, target)
                    elif custom:
                        verdict = contract_evidence.classify(result, custom)
                    elif result.exit_code == 0:
                        verdict = "pass"
                        if role == "executor":
                            docker_workspace.import_changes(cwd, root / "work", allowed,
                                deadline=deadline, cancelled=lambda: _cancelled(folder, state))
                    else:
                        # Opaque nonzero gate/review exits do not assert a counterexample.
                        verdict = f"exit_{result.exit_code}" if role == "executor" else "docker_check_failed"
            except docker_workspace.WorkspaceError as exc:
                verdict = str(exc)
            except docker_runner.RunnerError as exc:
                verdict = {"docker_session_timeout": "timeout",
                           "docker_session_cancelled": "cancelled"}.get(str(exc), "launch_error")
            except OSError:
                verdict = "launch_error"
        else:
            spec = dict(argv=cmd.argv, env=env, cwd=str(private if native is not None else cwd),
                        markers=list(map(str, _markers(folder, state))), deadline=deadline)
            result = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), "_supervise"],
                                    input=json.dumps(spec), capture_output=True, text=True,
                                    pass_fds=(lock,), env=_env(folder))
            verdict = result.stdout.strip() if result.returncode == 0 else "launch_error"
        metrics = _metrics(metrics_path) if metered else {}
        if native is not None and "output" in native:
            native["result"] = (_read_bounded(private / native["output"][1], PROPOSAL_RESPONSE_BYTES)
                                if verdict == "pass" else None)
        if verdict == "pass":
            metrics.pop("native_diagnostic", None)
    if metrics_sink is not None:
        metrics_sink.update(metrics)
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



def _budgeted_step(p, *args, **kwargs):
    """Reserve in the controller, never give the worker the ledger path."""
    if p.shared_hermes_budget is None:
        return _execute(*args, **kwargs)
    budget = HermesBudget(Path(p.shared_hermes_budget["path"]), p.shared_hermes_budget["limit"])
    metrics = {}
    try:
        budget.admit()
        try:
            return _execute(*args, metrics_sink=metrics, **kwargs)
        finally:
            budget.settle(metrics.get("tokens", {}).get("total"))
    except HermesBudgetStop as exc:
        raise CostStop(str(exc)) from None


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
                key = os.fsencode("worktree " + str(path))
                record = next((entry.split(b"\0") for entry in registered.split(b"\0\0")
                               if entry.startswith(key + b"\0")), None)
                if record is None:
                    # A crash before Git registered this controller-owned directory.
                    shutil.rmtree(path)
                elif b"locked initializing" in record:
                    # A deadline can kill worktree add before Git clears its temporary
                    # lock. Override only that lock on this exact private allocation.
                    _git(folder, clone, "worktree", "remove", "--force", "--force", path, cleanup=True)
                else:
                    raise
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


def _metering_by_role(events):
    """Per-role report from persisted events. A start without a result stays in the denominator."""
    report = {}
    for role in ("executor", "review"):
        dispatches = cost_reports = cost = 0
        tokens, counts = {}, dict.fromkeys(TOKEN_FIELDS, 0)
        for event in events:
            if event["stage"] == role:
                dispatches += 1
            elif event["stage"] == role + "_result":
                metrics = event.get("metrics") or {}
                if "cost" in metrics:
                    cost_reports += 1
                    cost += metrics["cost"]
                for k, v in (metrics.get("tokens") or {}).items():
                    if k in counts:
                        counts[k] += 1
                        tokens[k] = tokens.get(k, 0) + v
        report[role] = dict(
            dispatches=dispatches, cost_reports=cost_reports, token_reports=counts,
            cost=cost if dispatches and cost_reports == dispatches else None,
            usage={k: v for k, v in tokens.items() if counts[k] == dispatches} or None)
    return report


_WORKER_FAILURES = {
    "exit_30": "invalid_response_json", "exit_31": "invalid_response_shape",
    "exit_32": "source_fragment_not_unique", "exit_33": "source_changed",
    "exit_34": "local_response_timeout", "exit_35": "local_response_incomplete",
    "exit_36": "local_response_empty", "exit_37": "local_response_protocol",
    "exit_38": "local_response_unavailable",
}
_CANDIDATE_FAILURES = frozenset({
    "scope_violation", "no_changes", "proposal_missing", "proposal_rejected", "unsupported_file_type",
})
_STEP_FAILURES = frozenset({"no_result", "timeout", "cancelled", "budget", "launch_error", "time_budget",
                           "scope_violation", "unsupported_file_type"})


def _receipt_failure(attempt, route, reviewer):
    """Describe observed failure without trusting route labels or parsing arbitrary tool output."""
    def classify(step, command, phase):
        result = step["result"]
        if not isinstance(result, str) or (result not in _STEP_FAILURES and result not in {"docker_check_failed", "docker_test_failed", "docker_build_failed", "docker_evidence_invalid", "docker_adapter_error"}
                                          and not re.fullmatch(r"exit_[1-9][0-9]{0,2}", result)):
            return None
        code = "result_not_recorded" if result == "no_result" else result
        # Interpret adapter codes only for controller-owned entry points; route names are not evidence.
        entrypoint = tuple(command.argv)
        if (phase in ("executor", "review") and len(entrypoint) == 4
                and entrypoint[:2] == (sys.executable, "-I")):
            if entrypoint[2] == str(_ADAPTER.with_name("worker.py")):
                code = _WORKER_FAILURES.get(result, code)
            elif entrypoint[2] == str(_ADAPTER):
                diagnostic = native_diagnostic(step.get("native_diagnostic"))
                if diagnostic is not None:
                    code = diagnostic["code"]
        row = {"phase": phase, "code": code}
        name = step.get("name")
        if phase != "executor" and isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", name):
            row["check"] = name
        return row

    failure = classify(attempt["executor"], route, "executor")
    if failure is None:
        for step in attempt["checks"]:
            failure = classify(step, reviewer, step["role"])
            if failure:
                break
    if failure is None:
        reason = attempt.get("rollback_reason")
        if reason in _CANDIDATE_FAILURES:
            failure = {"phase": "candidate", "code": reason}
        elif reason in ("cancelled", "time_budget"):
            failure = {"phase": "controller", "code": reason}
    return failure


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
    # An attempt number is allocated before dispatch. Report only a retry that actually started.
    next_executor = None
    for number, attempt in reversed(list(attempts.items())):
        route = policy.routes[min(number - 1, len(policy.routes) - 1)]
        failure = _receipt_failure(attempt, route, policy.reviewer)
        if failure:
            failure["rollback_recorded"] = "rollback_reason" in attempt
            if next_executor is None:
                failure["next_action"] = "stopped"
            else:
                next_number, next_route = next_executor
                failure.update(next_action="retry" if route == next_route else "fallback", next_attempt=next_number)
            attempt["failure"] = failure
        if attempt["executor"]["result"] != "not_run":
            next_executor = number, route
    result = dict(version=1, decision=state["status"], reason=state["reason"], base_sha=state["base"],
                  accepted_sha=state["commit"], policy_sha256=state["policy"], attempts=list(attempts.values()))
    result["metering_by_role"] = _metering_by_role(state["events"])
    result["unmetered_roles"] = ["hermes", "background"]
    if policy.isolation != "none":
        result["isolation"] = policy.isolation
    if policy.docker_verifier is not None:
        result["verifier_image_id"] = policy.docker_verifier["image_id"]
    if policy.native_proposal_only:
        result["native_proposal_only"] = True
    if policy.shared_hermes_budget is not None:
        result["shared_hermes_token_limit"] = policy.shared_hermes_budget["limit"]
    if policy.max_tokens_by_role:
        result["max_tokens_by_role"] = dict(policy.max_tokens_by_role)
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
        if policy.max_tokens_by_role:
            result["task_contract"]["budget"]["max_tokens_by_role"] = dict(policy.max_tokens_by_role)
    if policy.verification is not None:
        verification.enrich(result, state, policy)
    return result


def _finish(folder, state, outcome, reason, *, policy=None):
    state.update(status=outcome, reason=reason, elapsed_seconds=time.time()-state["started"])
    if policy is not None:
        state["verification_receipt"] = _receipt(state, policy)
    _event(folder, state, outcome, reason=reason)
    return state


def _external_candidate(folder, tree, state, p):
    ext = p.external
    if "candidate" in ext:
        sha = ext["candidate"]
        if _git(folder, tree, "cat-file", "-t", sha).strip() != b"commit":
            return None, "invalid_candidate"
        _git(folder, tree, "merge-base", "--is-ancestor", state["base"], sha)
        return sha, "pass"
    raw = _read_bounded(folder.parent / "candidate.patch", 8 * 1024 * 1024)
    if not raw or hashlib.sha256(raw).hexdigest() != ext["patch_sha256"]:
        return None, "patch_mismatch"
    with tempfile.NamedTemporaryFile(dir=folder / "scratch") as patch:
        patch.write(raw)
        patch.flush()
        _git(folder, tree, "apply", "--index", "--whitespace=nowarn", patch.name)
    return _candidate(folder, tree, state, p.allowed_paths)


def _scope(folder, state, commit, allowed):
    clone = folder / "clone"
    raw = _git(folder, clone, "diff", "--no-ext-diff", "--no-textconv", "--name-only",
               "--no-renames", "-z", state["base"], commit)
    files = {os.fsdecode(x) for x in raw.split(b"\0") if x}
    if not files:
        return set(), "empty_candidate"
    if not files.issubset(allowed):
        return set(), "scope_violation"
    for entry in _git(folder, clone, "ls-tree", "-z", commit, "--", *sorted(files)).split(b"\0"):
        if entry and entry.split(b" ", 1)[0] not in (b"100644", b"100755"):
            return set(), "unsupported_file_type"
    return files, "pass"


def _run(repo, folder, p, lock, cancel_file, contract):
    settings = dataclasses.asdict(p)
    for key in ("verification", "external"):
        if settings[key] is None:
            settings.pop(key)
    if p.docker_verifier is None:
        settings.pop("docker_verifier")
    if p.isolation == "none":
        settings.pop("isolation")
        settings.pop("runtimes")  # Legacy profiles keep their original fingerprints.
    # Preserve fingerprints of jobs provisioned before metered admission was added.
    if p.shared_hermes_budget is None:
        settings.pop("shared_hermes_budget")
    if p.max_cost_usd is None:
        settings.pop("max_cost_usd")
    if not p.conditional_gates:
        settings.pop("conditional_gates")  # Preserve original provisioned policy fingerprints.
    if not p.native_proposal_only:
        settings.pop("native_proposal_only")
    if not p.max_tokens_by_role:
        settings.pop("max_tokens_by_role")  # Unlimited profiles keep their original fingerprints.
    fingerprint = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
    state_file = folder / "state.json"
    clone = folder / "clone"
    if not state_file.exists():
        if any(folder.iterdir()):
            raise ValueError("new run requires an empty directory")
        base = (p.external["base"] if p.external else
                _git(folder, repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip())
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
    if scratch.is_symlink() or (scratch.exists() and not scratch.is_dir()):
        raise ValueError("invalid_scratch_directory")
    if scratch.exists():
        # The supervisor inherits the run flock and has finished container cleanup.
        # Preserve the parent directory identity: Docker Desktop file sharing can
        # retain a stale bind-mount lookup if it is removed and immediately recreated.
        for entry in scratch.iterdir():
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
    else:
        scratch.mkdir(mode=0o700)
    if _cancelled(folder, state):
        return _finish(folder, state, "cancelled", "cancelled", policy=p)
    if stop := _stop_reason(state):
        return _finish(folder, state, "exhausted", stop, policy=p)
    if p.verification is not None:
        state["admission"] = verification.admission(p)
        if state["admission"]["issues"]:
            return _finish(folder, state, "failed", state["admission"]["issues"][0], policy=p)
    if p.isolation == "docker":
        try:
            if os.getuid() == 0:
                raise docker_runner.RunnerError("nonroot_step_owner_required")
            docker_runner.check_available(context=p.docker_verifier["context"], image_id=p.docker_verifier["image_id"])
        except docker_runner.RunnerError as exc:
            return _finish(folder, state, "failed", "isolation_unavailable/" + str(exc), policy=p)
    if not clone.exists():
        # Clone into a fresh staging directory. Only the completed copy becomes visible.
        with tempfile.TemporaryDirectory(dir=scratch) as staging:
            temporary = Path(staging) / "clone"
            _git(folder, folder, "clone", "--no-local", "--no-checkout", repo, temporary)
            _git(folder, temporary, "remote", "remove", "origin")
            if p.external:
                # CI often checks out a detached commit not reachable from any branch.
                ids = [p.external[k] for k in ("base", "candidate") if k in p.external]
                _git(folder, temporary, "fetch", "--no-tags", "--no-recurse-submodules", repo, *ids)
                for sha in ids:
                    if _git(folder, temporary, "rev-parse", "--verify", sha).decode().strip() != sha:
                        raise ValueError("invalid_object_id")
                if _git(folder, temporary, "cat-file", "-t", ids[0]).strip() != b"commit":
                    raise ValueError("invalid_base")
            temporary.rename(clone)
    proposal = None
    if p.native_proposal_only:
        try:
            # Confinement was located above; refuse here before any context reaches a model.
            proposal = _proposal_setup(folder, state, p)
        except ValueError as exc:
            return _finish(folder, state, "failed", "native_proposal/" + str(exc), policy=p)

    while state["attempt"] < p.max_attempts:
        if _cancelled(folder, state):
            return _finish(folder, state, "cancelled", "cancelled", policy=p)
        if time.time() >= state["deadline"]:
            return _finish(folder, state, "exhausted", "time_budget", policy=p)
        _admit(state, p.max_cost_usd)
        _admit_tokens(state, p.max_tokens_by_role, "executor")
        index = min(state["attempt"], len(p.routes)-1)
        state["attempt"] += 1
        if index and index == state["attempt"] - 1:
            state["escalations"] += 1
        tree = _tree(folder, state, f"attempt-{state['attempt']}", state["base"])
        route = p.routes[index]
        feedback = None
        native = None
        if proposal:
            native = {"inputs": {"COMMITVERDICT_PROPOSAL_CONTEXT": ("context.json", proposal["payload"])},
                      "output": ("COMMITVERDICT_PROPOSAL_FILE", "proposal.json")}
        if p.external:
            commit, verdict = _external_candidate(folder, tree, state, p)
        else:
            verdict = _budgeted_step(p, folder, lock, state, route, tree, "executor", p.step_seconds,
                                     docker=p.docker_verifier, allowed=p.allowed_paths, native=native)
        if verdict == "pass" and proposal:
            # The controller, not the model, writes validated text into its own disposable worktree.
            verdict = _apply_proposal(tree, native.get("result"), proposal["context"])
        if verdict == "pass" and not p.external:
            commit, verdict = _candidate(folder, tree, state, p.allowed_paths)
        if verdict == "pass":
            _event(folder, state, "candidate", sha=commit)
            # Route by the controller's committed diff, not the task text or worker metadata.
            matched, verdict = _scope(folder, state, commit, p.allowed_paths)
            if verdict != "pass":
                _recover(folder, state)
                _event(folder, state, "rollback", reason=verdict)
                return _finish(folder, state, "exhausted", verdict, policy=p)
            if p.verification is not None:
                _event(folder, state, "scope", files=sorted(matched))
            checks = verification.check_plan(p, matched)
            for i, (role, check, required) in enumerate(checks):
                if not required:
                    _event(folder, state, "gate_skipped", name=check.name, result="not_applicable")
                    continue
                if role == "review":
                    _admit(state, p.max_cost_usd)
                    _admit_tokens(state, p.max_tokens_by_role, "review")
                inspect = native = extra = None
                if role == "review" and proposal and proposal["reviewer_outside"]:
                    # The controller's no-tool reviewer gets bounded controller evidence, never a checkout.
                    diff = _git(folder, clone, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                                state["base"], commit, "--", *p.allowed_paths)
                    native = {"inputs": {"COMMITVERDICT_REVIEW_DIFF": ("candidate.diff", diff[:REVIEW_DIFF_BYTES + 1])}}
                    extra = {"COMMITVERDICT_CANDIDATE": commit}
                else:
                    inspect = _tree(folder, state, f"check-{state['attempt']}-{i}", commit)
                execute = _budgeted_step if role == "review" else _execute
                policy_arg = (p,) if role == "review" else ()
                verdict = execute(*policy_arg, folder, lock, state, check, inspect, role, p.step_seconds,
                                  docker=p.docker_verifier, external=p.external is not None,
                                  extra_env=extra, candidate=commit, native=native)
                if inspect is not None:
                    _git(folder, clone, "worktree", "remove", "--force", inspect)
                if verdict != "pass":
                    event = state["events"][-1]
                    feedback = check_feedback(dict(stage=role, check=check.name, result=verdict,
                        finding=(event.get("metrics") or {}).get("review_finding")))
                    if feedback and p.verification is not None:
                        examples = state.setdefault("counterexamples", [])
                        for row in verification.failures(p.verification, matched, check.name, verdict):
                            if row not in examples:
                                examples.append(row)
                    verdict = f"{role}/{check.name}/{verdict}"
                    break
        if _cancelled(folder, state):
            verdict = "cancelled"
        elif time.time() >= state["deadline"]:
            verdict = "time_budget"
        if verdict == "pass":
            if p.verification is not None:
                observed = [(e["stage"], e["name"], e["result"]) for e in state["events"]
                            if e["attempt"] == state["attempt"] and e["stage"] in ("gate_result", "review_result")]
                if observed != [(role + "_result", check.name, "pass") for role, check, required in checks if required]:
                    _recover(folder, state)
                    return _finish(folder, state, "failed", "incomplete_evidence", policy=p)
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
    if policy.shared_hermes_budget is not None:
        supplied = Path(policy.shared_hermes_budget["path"])
        ledger = supplied.resolve()
        if supplied.is_symlink() or any(ledger == root or ledger.is_relative_to(root) for root in (repo, folder)):
            raise ValueError("shared Hermes budget must be outside the repo and run directory")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            return _run(repo, folder, policy, lock, str(Path(cancel_file).resolve()) if cancel_file else None,
                        contract)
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
