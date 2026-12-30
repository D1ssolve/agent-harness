"""Registered paired evaluation: two operator-registered native baseline jobs per corpus case.

Trust model: the operator owns the control directory and the manifest, and approves the exact
preflight plan outside this CLI. Without --execute nothing is started; the preflight prints only
case/job IDs, pinned bases, AB/BA order, budget and the approval digest. --execute PLAN_SHA256
explicitly executes that reviewed plan; it is not a substitute for that approval.

Only existing server entry points are used: read_job, and call() with job_start, job_status and
job_cancel. No retries or resumes: request IDs derive from the plan digest, so a repeated
invocation reattaches through the server's own request_id dedupe instead of starting new work.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from .cases import CASES
from .corpus import candidate_files, fingerprint
from .paired import compare_reports
from .runner import _terminal_stage

MODE = "registered-native"
REVIEWER = "registered-native-review"
FILES = ("solution.py", "test_visible.py")
BUDGET_KEYS = ("step_seconds", "total_seconds", "max_cost_usd")
RECEIPT_KEYS = {"decision", "reason", "base_sha", "accepted_sha", "policy_sha256", "attempts"}
MAX_STARTS = 4
POLL_SECONDS = 2.0
GRACE_SECONDS = 30
ACTIVE, DECIDED = {"queued", "running"}, {"accepted", "exhausted"}
PASSING = {"pass", "not_applicable"}
JOB = re.compile(r"[a-zA-Z0-9_-]{1,64}")
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
RUN_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
NATIVE_STOP = re.compile(r"native_(stop|error)")
NOTE = ("model_used is true because these jobs dispatch the native OmO baseline route, but a terminal "
        "run does not by itself prove live inference happened. Outcomes come from controller receipts, "
        "never from model text; cost is reported as the server returned it, never inferred.")


class PlanError(ValueError):
    """The batch is not runnable as approved; raised before any job call."""


class Halt(Exception):
    """A safe diagnostic code that stops the batch without a comparison."""


def _server():
    from commitverdict import server
    return server


def _load_manifest(path):
    def unique(pairs):
        if len({key for key, _ in pairs}) != len(pairs):
            raise PlanError("duplicate manifest key")
        return dict(pairs)
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PlanError(f"unreadable manifest ({type(exc).__name__})") from None
    if (not isinstance(data, dict) or set(data) != {"version", "cases"} or type(data["version"]) is not int
            or data["version"] != 1 or not isinstance(data["cases"], list) or not 1 <= len(data["cases"]) <= 2):
        raise PlanError("manifest must be {\"version\": 1, \"cases\": [1-2 entries]}")
    order = {case.id: index for index, case in enumerate(CASES)}
    for entry in data["cases"]:
        if (not isinstance(entry, dict) or set(entry) != {"case", "left", "right", "base"}
                or not all(isinstance(value, str) for value in entry.values())):
            raise PlanError("each manifest case needs exactly string case, left, right and base")
        if entry["case"] not in order:
            raise PlanError("unknown case id")
        if not (JOB.fullmatch(entry["left"]) and JOB.fullmatch(entry["right"])):
            raise PlanError("invalid job name")
        if not SHA.fullmatch(entry["base"]):
            raise PlanError("base must be a full lowercase commit SHA")
    if len({entry["case"] for entry in data["cases"]}) != len(data["cases"]):
        raise PlanError("duplicate case id")
    jobs = [entry[side] for entry in data["cases"] for side in ("left", "right")]
    if len(set(jobs)) != len(jobs):
        raise PlanError("every job in the batch must be distinct")
    return sorted(data["cases"], key=lambda entry: order[entry["case"]])


def _profile(api, control, name):
    try:
        data = api.read_job(control, name)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise PlanError(f"job {name} is not a valid registered job ({type(exc).__name__})") from None
    task, attempts = data.get("native_baseline_task"), data.get("native_baseline_attempts", 1)
    gates = data.get("gates")
    checks = {
        "native_baseline_task": isinstance(task, str) and bool(task.strip()),
        "allow_native_engineering": data.get("allow_native_engineering") is True,
        "native_block_mcp": data.get("native_block_mcp") is True,
        "single_attempt": type(attempts) is int and attempts == 1,
        "allowed_paths": data.get("allowed_paths") == ["solution.py"],
        "gates": isinstance(gates, list) and len(gates) >= 2,
        "no_worktree_binding": "worktree_binding" not in data,
        "isolation": data.get("isolation", "none") == "none"
                     or (data.get("native_proposal_only") is True and data.get("isolation") == "docker"),
    }
    failed = sorted(key for key, ok in checks.items() if not ok)
    if failed:
        raise PlanError(f"job {name} is not an approved registered native baseline: {', '.join(failed)}")
    return data


def _git(case_id, repo, *args):
    env = {"PATH": os.environ.get("PATH", os.defpath), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
    try:
        return subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(repo), *args], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        raise PlanError(f"case {case_id}: git {args[0]} failed on the fixture") from None


def _check_fixture(case, repo, base):
    expected = candidate_files(case)
    if sorted(expected) != sorted(FILES):
        raise PlanError(f"case {case.id}: corpus candidate files are not exactly {', '.join(FILES)}")
    if Path(_git(case.id, repo, "rev-parse", "--show-toplevel").decode().strip()).resolve() != repo:
        raise PlanError(f"case {case.id}: repository is not a Git top level")
    with os.scandir(repo) as entries:
        found = {entry.name: entry for entry in entries}
    if (set(found) != {".git", *FILES} or not found[".git"].is_dir(follow_symlinks=False)
            or not all(found[name].is_file(follow_symlinks=False) for name in FILES)):
        raise PlanError(f"case {case.id}: fixture must hold only .git, {', '.join(FILES)}")
    if _git(case.id, repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip() != base:
        raise PlanError(f"case {case.id}: HEAD is not the pinned base")
    if _git(case.id, repo, "status", "--porcelain=v1", "-z", "--ignored", "--untracked-files=all"):
        raise PlanError(f"case {case.id}: fixture is not clean")
    if sorted(_git(case.id, repo, "ls-tree", "-r", "-z", "--name-only", "HEAD").split(b"\0")[:-1]) != \
            sorted(name.encode() for name in FILES):
        raise PlanError(f"case {case.id}: committed tree is not exactly {', '.join(FILES)}")
    for name in FILES:
        want = expected[name].encode()
        if (repo / name).read_bytes() != want or _git(case.id, repo, "cat-file", "blob", f"HEAD:{name}") != want:
            raise PlanError(f"case {case.id}: {name} differs from the corpus")


def preflight(control, manifest, api=None):
    """Validate the entire batch without any job call and return the safe, digest-bound plan."""
    api = api or _server()
    control = Path(control).resolve()
    if not control.is_dir():
        raise PlanError("control directory not found")
    cases = {case.id: case for case in CASES}
    bound, budget = [], None
    for entry in _load_manifest(manifest):
        case = cases[entry["case"]]
        left, right = (_profile(api, control, entry[side]) for side in ("left", "right"))
        if ({k: v for k, v in left.items() if k != "native_baseline_task"}
                != {k: v for k, v in right.items() if k != "native_baseline_task"}):
            raise PlanError(f"case {case.id}: left and right profiles differ beyond native_baseline_task")
        repo = Path(left["repo"]).resolve()
        # Omitted and {} both mean unlimited; 0 is a real cap. Shared nonempty caps join the digest-bound budget.
        caps = left.get("max_tokens_by_role") or {}
        case_budget = {"max_attempts": 1, **{key: left.get(key) for key in BUDGET_KEYS},
                       **({"max_tokens_by_role": caps} if caps else {})}
        if budget is not None and budget.get("max_tokens_by_role", {}) != caps:
            raise PlanError("per-role token caps differ across cases")
        if budget not in (None, case_budget):
            raise PlanError("budget differs across cases")
        budget = case_budget
        _check_fixture(case, repo, entry["base"])
        bound.append({"case": case.id, "fixture_sha256": fingerprint(case), "base": entry["base"], "repo": str(repo),
                      "left": {"job": entry["left"], "profile": left},
                      "right": {"job": entry["right"], "profile": right}})
    order = [(index, side) for index in range(len(bound))
             for side in (("left", "right") if index % 2 == 0 else ("right", "left"))]
    if len(order) > MAX_STARTS:
        raise PlanError("too many starts in one batch")
    canonical = json.dumps({"version": 1, "control": str(control), "budget": budget, "cases": bound,
                            "order": [[bound[index]["case"], side] for index, side in order]},
                           sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    return {"version": 1, "mode": MODE, "plan_sha256": digest, "budget": budget,
            "cases": [{"case": item["case"], "fixture_sha256": item["fixture_sha256"], "base": item["base"],
                       "left_job": item["left"]["job"], "right_job": item["right"]["job"]} for item in bound],
            "trials": [{"position": n, "case": bound[index]["case"], "side": side, "job": bound[index][side]["job"],
                        "request_id": f"reg-{digest[:32]}-{n}"} for n, (index, side) in enumerate(order)]}


def _native_env():
    # Same resolution as the server's own CLI, and only once an approved plan is being executed.
    if "COMMITVERDICT_OMO_BIN" not in os.environ:
        binary = shutil.which("omo")
        if not binary:
            raise PlanError("missing installed omo executable")
        os.environ["COMMITVERDICT_OMO_BIN"] = binary
    os.environ.setdefault("COMMITVERDICT_OMO_HOME", str(Path.home()))


def _diagnostic(exc):
    code = str(exc)
    if "provider_auth" in code:
        return "provider_auth"
    return "protocol_error:" + (code if re.fullmatch(r"[a-z_]{1,64}", code) else type(exc).__name__)


def _stop(state):
    receipt = state.get("verification_receipt")
    receipt = receipt if isinstance(receipt, dict) else {}
    reasons = [text for text in (state.get("reason"), receipt.get("reason")) if isinstance(text, str)]
    records = receipt.get("attempts") if isinstance(receipt.get("attempts"), list) else []
    native = [item["native_diagnostic"] for record in records if isinstance(record, dict)
              for item in (record.get("executor"), *(record.get("checks") if isinstance(record.get("checks"), list) else ()))
              if isinstance(item, dict) and item.get("native_diagnostic") is not None]
    if any("provider_auth" in text for text in reasons + [json.dumps(item, default=str) for item in native]):
        return "provider_auth"
    if state.get("status") == "error" or native or any(NATIVE_STOP.search(text) for text in reasons):
        return "native_error"
    return None


def _evidence(state, case, budget):
    receipt, status, attempt, elapsed = (state.get("verification_receipt"), state["status"], state.get("attempt"),
                                         state.get("elapsed_seconds"))
    records = receipt.get("attempts") if isinstance(receipt, dict) else None
    last = records[-1] if isinstance(records, list) and records else None
    checks = last.get("checks") if isinstance(last, dict) else None
    if (not isinstance(receipt, dict) or not RECEIPT_KEYS <= set(receipt) or "usage" not in state
            or "cost" not in state or type(elapsed) not in (int, float) or not elapsed >= 0
            or not isinstance(last, dict) or not isinstance(last.get("executor"), dict)
            or not isinstance(last.get("candidate_sha"), str) or not SHA.fullmatch(last["candidate_sha"])
            or not isinstance(checks, list) or not checks
            or not all(isinstance(c, dict) and isinstance(c.get("role"), str) and isinstance(c.get("result"), str)
                       for c in checks)
            or not isinstance(receipt["policy_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", receipt["policy_sha256"])):
        raise Halt("incomplete_evidence")
    if receipt["base_sha"] != case["base"]:
        raise Halt("receipt_base_mismatch")
    if receipt["decision"] != status:
        raise Halt("receipt_outcome_mismatch")
    if type(attempt) is not int or attempt != len(records) or not 1 <= attempt <= budget["max_attempts"]:
        raise Halt("receipt_budget_mismatch")
    candidate, results = last["candidate_sha"], [check["result"] for check in checks]
    review = [check["result"] for check in checks if check["role"] == "review"]
    if status == "accepted":
        if (receipt["accepted_sha"] != candidate or any(result not in PASSING for result in results)
                or not review or any(result != "pass" for result in review)):
            raise Halt("accepted_evidence_mismatch")
    elif (receipt["accepted_sha"] is not None or candidate == case["base"]
          or all(result in PASSING | {"not_run"} for result in results)):
        raise Halt("exhausted_without_candidate_failure")
    try:
        stage = _terminal_stage(receipt)
    except (KeyError, TypeError, ValueError, IndexError):
        raise Halt("incomplete_evidence") from None
    return {"case": case["case"], "fixture_sha256": case["fixture_sha256"], "decision": receipt["decision"],
            "terminal_stage": stage, "elapsed_seconds": elapsed, "attempts": attempt,
            "interventions": 0, "usage": state["usage"], "cost": state["cost"],
            "verification_receipt": {key: receipt[key] for key in ("base_sha", "decision", "accepted_sha")}}


class _Batch:
    def __init__(self, api, control, manifest, plan, sleep, clock):
        self.api, self.control, self.manifest, self.plan = api, control, manifest, plan
        self.sleep, self.clock = sleep, clock
        self.runs, self.trials, self.outstanding = [], {"left": [], "right": []}, None

    def recheck(self):
        try:
            digest = preflight(self.control, self.manifest, self.api)["plan_sha256"]
        except PlanError:
            raise Halt("fixture_or_plan_changed") from None
        if digest != self.plan["plan_sha256"]:
            raise Halt("fixture_or_plan_changed")

    def call(self, name, args):
        try:
            state = self.api.call(self.control, name, args)
        except Exception as exc:  # server boundary: any failure becomes a safe halt code
            raise Halt(_diagnostic(exc)) from None
        if not isinstance(state, dict) or not isinstance(state.get("run_id"), str) \
                or not RUN_ID.fullmatch(state["run_id"]) or state["run_id"] != args.get("run_id", state["run_id"]):
            raise Halt("protocol_error:run_id")
        return state

    def trial(self, trial):
        self.recheck()
        case = next(item for item in self.plan["cases"] if item["case"] == trial["case"])
        state = self.call("job_start", {"job": trial["job"], "request_id": trial["request_id"]})
        run_id = state["run_id"]
        if any(row["run_id"] == run_id for row in self.runs):
            raise Halt("protocol_error:duplicate_run")
        row = {**trial, "run_id": run_id}
        self.runs.append(row)
        deadline = self.clock() + self.plan["budget"]["total_seconds"] + GRACE_SECONDS
        while True:
            self.outstanding = run_id if state.get("status") in ACTIVE else None
            status = state.get("status")
            row["status"] = status if isinstance(status, str) and re.fullmatch(r"[a-z_]{1,32}", status) else "invalid"
            stop = _stop(state)
            if stop:
                raise Halt(stop)
            if self.outstanding is None:
                break
            if self.clock() >= deadline:
                raise Halt("timeout")
            self.sleep(POLL_SECONDS)
            state = self.call("job_status", {"run_id": run_id})
        if status not in DECIDED:
            raise Halt(f"run_{row['status']}")
        self.trials[trial["side"]].append({"configuration": trial["side"], **_evidence(state, case, self.plan["budget"])})

    def cancel(self):
        run_id, self.outstanding = self.outstanding, None
        if run_id is None:
            return None
        try:
            self.api.call(self.control, "job_cancel", {"run_id": run_id})
        except (Exception, KeyboardInterrupt):
            return {"run_id": run_id, "status": "cancel_failed"}
        return {"run_id": run_id, "status": "cancel_requested"}


def execute(control, manifest, approved, *, api=None, sleep=time.sleep, clock=time.monotonic):
    """Run the approved plan sequentially; return (result, exit code). Raises PlanError before any job call."""
    api = api or _server()
    plan = preflight(control, manifest, api)
    if approved != plan["plan_sha256"]:
        raise PlanError("--execute digest does not match the current plan; review the preflight output again")
    _native_env()
    batch = _Batch(api, Path(control).resolve(), manifest, plan, sleep, clock)
    halt = None
    try:
        for trial in plan["trials"]:
            batch.trial(trial)
        batch.recheck()
    except Halt as exc:
        halt = str(exc)
    except KeyboardInterrupt:
        halt = "interrupted"
    result = {"version": 1, "mode": MODE, "plan_sha256": plan["plan_sha256"], "note": NOTE, "runs": batch.runs}
    if halt:
        return {**result, "complete": False, "halt": halt, "cancelled": batch.cancel(),
                "comparison": None}, 130 if halt == "interrupted" else 1
    reports = {side: {"version": 1, "mode": MODE, "model_used": True, "reviewer": REVIEWER,
                      "budget": plan["budget"], "trials": batch.trials[side]} for side in ("left", "right")}
    try:
        comparison = compare_reports(reports["left"], reports["right"], "left", "right")
    except (KeyError, TypeError, ValueError):
        return {**result, "complete": False, "halt": "comparison_rejected", "reports": reports, "comparison": None}, 1
    return {**result, "complete": True, "reports": reports, "comparison": comparison}, 0
