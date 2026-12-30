import contextlib
import copy
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest import mock
import uuid

from commitverdict.evaluation import registered
from commitverdict.evaluation.__main__ import main

CANDIDATE = "c" * 40
POLICY = "d" * 64
BUDGET = {"max_attempts": 1, "step_seconds": 60, "total_seconds": 120, "max_cost_usd": 1.0}


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout.strip()


def terminal(base, status="accepted", failed=None, record=None, **changes):
    """Controller job_status shape: top-level attempt int, receipt attempts as a list of attempt records."""
    accepted = status == "accepted"
    failed = ({} if accepted else {"held-out": "exit_1"}) if failed is None else failed
    checks, stopped = [], False
    for name in ("visible", "held-out", "review"):
        result = "not_run" if stopped else failed.get(name, "pass")
        stopped = stopped or result not in ("pass", "not_applicable")
        checks.append({"role": "review" if name == "review" else "gate", "name": name, "result": result})
    attempt = {"candidate_sha": CANDIDATE, "executor": {"name": "omo-native-direct", "result": "pass"},
               "checks": checks, **(record or {})}
    state = {"status": status, "reason": None, "attempt": 1, "elapsed_seconds": 12.5,
             "usage": {"input": 100, "output": 20}, "cost": 0.04,
             "commit": CANDIDATE if accepted else None,
             "verification_receipt": {"decision": status, "reason": "checks_passed" if accepted else "check_failed",
                                      "base_sha": base, "accepted_sha": CANDIDATE if accepted else None,
                                      "policy_sha256": POLICY, "attempts": [attempt]}}
    state.update(changes)
    return state


class FakeServer:
    """Local stub of server.read_job/server.call; never starts a process or contacts a provider."""

    def __init__(self, profiles):
        self.profiles, self.script, self.queues, self.calls = profiles, {}, {}, []

    def read_job(self, control, name):
        if name not in self.profiles:
            raise FileNotFoundError(name)
        return copy.deepcopy(self.profiles[name])

    def call(self, control, name, args):
        self.calls.append((name, dict(args)))
        if name == "job_cancel":
            return {"run_id": args["run_id"], "status": "cancelling"}
        if name == "job_start":
            run_id = str(uuid.uuid5(uuid.NAMESPACE_OID, f"native/{args['job']}/{args['request_id']}"))
            self.queues[run_id] = list(self.script[args["job"]])
        else:
            run_id = args["run_id"]
        queue = self.queues[run_id]
        step = queue.pop(0) if len(queue) > 1 else queue[0]
        step = step() if callable(step) else step
        if isinstance(step, BaseException):
            raise step
        return {"run_id": run_id, **step}

    def named(self, name):
        return [args for called, args in self.calls if called == name]


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class RegisteredEvaluationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.control = self.root / "control"
        self.control.mkdir()
        self.cases = list(registered.CASES[:2])
        self.ids = [case.id for case in self.cases]
        self.repos, self.bases, self.jobs, profiles = {}, {}, {}, {}
        for index, case in enumerate(self.cases):
            repo = self.repos[case.id] = self.root / f"fixture{index}"
            repo.mkdir()
            for name, text in registered.candidate_files(case).items():
                (repo / name).write_text(text, encoding="utf-8")
            git(repo, "init", "-q")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "fixture")
            self.bases[case.id] = git(repo, "rev-parse", "HEAD")
            self.jobs[case.id] = {side: f"job{index}-{side}" for side in ("left", "right")}
            for side, job in self.jobs[case.id].items():
                profiles[job] = self.profile(repo, f"SECRET-TASK {index} {side}")
        self.server = FakeServer(profiles)
        a, b = self.ids
        self.server.script = {
            self.jobs[a]["left"]: [{"status": "running"}, terminal(self.bases[a])],
            self.jobs[a]["right"]: [{"status": "queued"}, terminal(self.bases[a], "exhausted")],
            self.jobs[b]["right"]: [{"status": "running"}, terminal(self.bases[b], "exhausted",
                                                                    failed={"review": "review_correctness"})],
            self.jobs[b]["left"]: [{"status": "running"}, terminal(self.bases[b], failed={"visible": "not_applicable"},
                                                                   cost=None)],
        }
        self.clock = Clock()
        self.compare = mock.Mock(wraps=registered.compare_reports)
        self.manifest = self.root / "manifest.json"
        self.write_manifest(self.ids)
        for patch in (mock.patch.object(registered, "compare_reports", self.compare),
                      mock.patch.dict(os.environ, {"COMMITVERDICT_OMO_BIN": "/stub/omo", "COMMITVERDICT_OMO_HOME": str(self.root)})):
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def profile(repo, task):
        return {"repo": str(repo), "native_baseline_task": task, "allow_native_engineering": True,
                "native_block_mcp": True, "allowed_paths": ["solution.py"], "routes": [],
                "gates": [{"name": "visible", "argv": ["python", "-m", "pytest", "-q"]},
                          {"name": "held-out", "argv": ["python", "hidden_check.py"]}],
                "reviewer": {"name": "review", "argv": ["true"]}, "max_attempts": 1,
                "step_seconds": 60, "total_seconds": 120, "max_cost_usd": 1.0}

    def entry(self, case_id):
        return {"case": case_id, **self.jobs[case_id], "base": self.bases[case_id]}

    def write_manifest(self, ids):
        self.manifest.write_text(json.dumps({"version": 1, "cases": [self.entry(i) for i in ids]}), encoding="utf-8")

    def plan(self):
        return registered.preflight(self.control, self.manifest, self.server)

    def execute(self, digest=None):
        return registered.execute(self.control, self.manifest, digest or self.plan()["plan_sha256"],
                                  api=self.server, sleep=self.clock.sleep, clock=self.clock)

    def first_job(self):
        return self.jobs[self.ids[0]]["left"]

    def assert_halted(self, result, code, halt, starts=1):
        self.assertEqual((code, result["complete"], result["halt"], result["comparison"]), (1, False, halt, None))
        self.assertNotIn("reports", result)
        self.compare.assert_not_called()
        self.assertEqual(len(self.server.named("job_start")), starts)
        self.assertTrue(all(row["run_id"] for row in result["runs"]))

    def test_dry_run_prints_safe_plan_and_starts_nothing(self):
        out = io.StringIO()
        with mock.patch.object(registered, "_server", return_value=self.server), \
                mock.patch.object(registered.shutil, "which") as which, mock.patch.dict(os.environ), \
                contextlib.redirect_stdout(out):
            del os.environ["COMMITVERDICT_OMO_BIN"], os.environ["COMMITVERDICT_OMO_HOME"]
            code = main(["run-registered", "--control", str(self.control), "--manifest", str(self.manifest)])
        plan = json.loads(out.getvalue())
        self.assertEqual((code, self.server.calls), (0, []))
        which.assert_not_called()
        for secret in ("SECRET-TASK", "pytest", "hidden_check", str(self.root)):
            self.assertNotIn(secret, out.getvalue())
        self.assertRegex(plan["plan_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(plan["budget"], BUDGET)
        self.assertEqual([(c["case"], c["base"], c["fixture_sha256"]) for c in plan["cases"]],
                         [(c.id, self.bases[c.id], registered.fingerprint(c)) for c in self.cases])

    def test_digest_is_stable_and_binds_task_profile_and_base(self):
        digest = self.plan()["plan_sha256"]
        self.assertEqual(self.plan()["plan_sha256"], digest)
        job = self.jobs[self.ids[1]]["right"]
        original = copy.deepcopy(self.server.profiles[job])
        self.server.profiles[job]["native_baseline_task"] = "SECRET-TASK changed"
        self.assertNotEqual(self.plan()["plan_sha256"], digest)
        self.server.profiles[job] = original
        self.assertEqual(self.plan()["plan_sha256"], digest)
        repo = self.repos[self.ids[0]]
        git(repo, "commit", "-q", "--allow-empty", "-m", "rebase")
        self.bases[self.ids[0]] = git(repo, "rev-parse", "HEAD")
        self.write_manifest(self.ids)
        self.assertNotEqual(self.plan()["plan_sha256"], digest)

    def test_wrong_digest_is_refused_before_any_job_call(self):
        with self.assertRaises(registered.PlanError):
            self.execute("0" * 64)
        with mock.patch.object(registered, "_server", return_value=self.server), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["run-registered", "--control", str(self.control), "--manifest", str(self.manifest),
                  "--execute", "0" * 64])
        self.assertEqual(self.server.calls, [])

    def test_profile_mismatch_on_any_case_rejects_whole_batch_before_dispatch(self):
        job = self.jobs[self.ids[1]]["right"]
        mutations = {
            "gates": lambda p: p["gates"].pop(),
            "attempts": lambda p: p.update(native_baseline_attempts=2),
            "allowed_paths": lambda p: p.update(allowed_paths=["solution.py", "test_visible.py"]),
            "worktree_binding": lambda p: p.update(worktree_binding={"root": "/x"}),
            "block_mcp": lambda p: p.update(native_block_mcp=False),
            "engineering": lambda p: p.update(allow_native_engineering=False),
            "empty_task": lambda p: p.update(native_baseline_task=" "),
            "left_right_profile": lambda p: p.update(step_seconds=61),
        }
        for label, mutate in mutations.items():
            with self.subTest(label):
                original = copy.deepcopy(self.server.profiles[job])
                mutate(self.server.profiles[job])
                with self.assertRaises(registered.PlanError):
                    self.execute("0" * 64)
                self.server.profiles[job] = original
        for other in self.jobs[self.ids[1]].values():
            self.server.profiles[other]["total_seconds"] = 90
        with self.assertRaisesRegex(registered.PlanError, "budget"):
            self.plan()
        self.assertEqual(self.server.calls, [])

    def set_caps(self, case_id, caps):
        for job in self.jobs[case_id].values():
            if caps is None:
                self.server.profiles[job].pop("max_tokens_by_role", None)
            else:
                self.server.profiles[job]["max_tokens_by_role"] = dict(caps)

    def test_shared_token_caps_are_in_budget_and_digest_bound(self):
        legacy = self.plan()
        a, b = self.ids
        self.set_caps(a, {"executor": 5000, "review": 0})
        self.set_caps(b, {"review": 0, "executor": 5000})
        plan = self.plan()
        self.assertEqual(plan["budget"], {**BUDGET, "max_tokens_by_role": {"executor": 5000, "review": 0}})
        self.assertNotEqual(plan["plan_sha256"], legacy["plan_sha256"])
        self.assertEqual(self.plan()["plan_sha256"], plan["plan_sha256"])
        self.set_caps(b, {"executor": 5000, "review": 0})
        self.assertEqual(self.plan()["budget"], plan["budget"])
        self.assertEqual(self.server.calls, [])

    def test_differing_token_caps_across_cases_stop_before_any_launch(self):
        a, b = self.ids
        shared = {"executor": 5000, "review": 1000}
        mismatches = {
            "different_value": (shared, {"executor": 5000, "review": 999}),
            "absent_vs_configured": (None, shared),
            "empty_vs_configured": (shared, {}),
            "zero_vs_omitted": ({"executor": 0}, None),
            "zero_vs_empty": ({}, {"review": 0}),
            "extra_role": ({"executor": 5000}, shared),
        }
        for label, (first, second) in mismatches.items():
            with self.subTest(label):
                self.set_caps(a, first)
                self.set_caps(b, first)
                approved = self.plan()["plan_sha256"]
                self.set_caps(b, second)
                with self.assertRaisesRegex(registered.PlanError, "token caps differ"):
                    self.plan()
                with self.assertRaisesRegex(registered.PlanError, "token caps differ"):
                    self.execute(approved)
        self.assertEqual(self.server.named("job_start"), [])
        self.assertEqual(self.server.calls, [])

    def test_omitted_and_empty_token_caps_keep_legacy_budget(self):
        legacy = self.plan()
        self.assertEqual(legacy["budget"], BUDGET)
        a, b = self.ids
        self.set_caps(a, {})
        plan = self.plan()
        self.assertEqual(plan["budget"], BUDGET)
        self.assertNotIn("max_tokens_by_role", plan["budget"])
        self.set_caps(b, {})
        self.assertEqual(self.plan()["budget"], BUDGET)
        self.set_caps(a, None)
        self.set_caps(b, None)
        self.assertEqual(self.plan(), legacy)
        self.assertEqual(self.server.calls, [])

    def test_dirty_or_moved_fixture_is_rejected(self):
        repo = self.repos[self.ids[1]]
        def untracked():
            (repo / "notes.txt").write_text("x")
            return lambda: (repo / "notes.txt").unlink()
        def ignored():
            (repo / ".git/info/exclude").write_text("cache.bin\n")
            (repo / "cache.bin").write_text("x")
            return lambda: (repo / "cache.bin").unlink()
        def modified():
            (repo / "solution.py").write_text("changed\n")
            return lambda: git(repo, "checkout", "--", "solution.py")
        def moved():
            git(repo, "commit", "-q", "--allow-empty", "-m", "drift")
            return lambda: git(repo, "reset", "-q", "--hard", "HEAD~1")
        for change in (untracked, ignored, modified, moved):
            with self.subTest(change.__name__):
                undo = change()
                with self.assertRaises(registered.PlanError):
                    self.plan()
                undo()
        self.plan()
        self.assertEqual(self.server.calls, [])

    def test_manifest_shape_is_strict(self):
        a, b = (self.entry(i) for i in self.ids)
        bad = {"duplicate_case": [a, {**b, "case": a["case"]}], "same_job": [{**a, "right": a["left"]}],
               "reused_job": [a, {**b, "left": a["left"]}], "short_base": [{**a, "base": a["base"][:12]}],
               "upper_base": [{**a, "base": a["base"].upper()}], "path_field": [{**a, "repo": "/tmp/x"}],
               "command_field": [{**a, "task": "do it"}], "too_many": [a, b, {**b, "case": "case-c"}],
               "unknown_case": [{**a, "case": "no-such-case"}], "empty": []}
        for label, cases in bad.items():
            with self.subTest(label):
                self.manifest.write_text(json.dumps({"version": 1, "cases": cases}))
                with self.assertRaises(registered.PlanError):
                    self.plan()
        self.manifest.write_text('{"version": 1, "version": 1, "cases": []}')
        with self.assertRaises(registered.PlanError):
            self.plan()
        self.assertEqual(self.server.calls, [])

    def test_ab_ba_order_with_stable_unique_request_ids(self):
        self.write_manifest(list(reversed(self.ids)))
        plan = self.plan()
        a, b = self.ids
        self.assertEqual([(t["case"], t["side"]) for t in plan["trials"]],
                         [(a, "left"), (a, "right"), (b, "right"), (b, "left")])
        ids = [t["request_id"] for t in plan["trials"]]
        self.assertEqual(len(set(ids)), 4)
        self.assertTrue(all(re.fullmatch(rf"reg-{plan['plan_sha256'][:32]}-[0-3]", rid) for rid in ids))
        self.assertEqual(self.plan(), plan)
        result, code = self.execute(plan["plan_sha256"])
        self.assertEqual(code, 0)
        self.assertEqual(self.server.named("job_start"), [{"job": t["job"], "request_id": t["request_id"]}
                                                          for t in plan["trials"]])

    def test_success_returns_receipt_backed_reports_and_comparison(self):
        result, code = self.execute()
        self.assertEqual((code, result["complete"]), (0, True))
        left, right = result["reports"]["left"], result["reports"]["right"]
        self.compare.assert_called_once_with(left, right, "left", "right")
        self.assertIsNotNone(result["comparison"])
        for report in (left, right):
            self.assertEqual({k: report[k] for k in ("version", "mode", "model_used", "reviewer", "budget")},
                             {"version": 1, "mode": "registered-native", "model_used": True,
                              "reviewer": "registered-native-review", "budget": BUDGET})
        a, b = self.cases
        first = dict(left["trials"][0])
        self.assertIsInstance(first.pop("terminal_stage"), str)
        self.assertEqual(first, {
            "configuration": "left", "case": a.id, "fixture_sha256": registered.fingerprint(a), "decision": "accepted",
            "elapsed_seconds": 12.5, "attempts": 1, "interventions": 0,
            "usage": {"input": 100, "output": 20}, "cost": 0.04,
            "verification_receipt": {"base_sha": self.bases[a.id], "decision": "accepted", "accepted_sha": CANDIDATE}})
        self.assertEqual((left["trials"][1]["case"], left["trials"][1]["cost"]), (b.id, None))
        self.assertEqual([(t["case"], t["decision"], t["terminal_stage"]) for t in right["trials"]],
                         [(a.id, "exhausted", "held-out"), (b.id, "exhausted", "review")])
        self.assertEqual([t["verification_receipt"]["accepted_sha"] for t in right["trials"]], [None, None])
        self.assertEqual(self.server.named("job_cancel"), [])

    def test_timeout_cancels_outstanding_run_and_stops(self):
        self.server.script[self.first_job()] = [{"status": "running"}]
        result, code = self.execute()
        self.assert_halted(result, code, "timeout")
        run_id = result["runs"][0]["run_id"]
        self.assertEqual(self.server.named("job_cancel"), [{"run_id": run_id}])
        self.assertEqual(result["cancelled"], {"run_id": run_id, "status": "cancel_requested"})
        self.assertGreaterEqual(self.clock.now, BUDGET["total_seconds"])

    def test_stops_on_auth_native_protocol_and_evidence_failures(self):
        base = self.bases[self.ids[0]]
        receipt = terminal(base)["verification_receipt"]
        record = receipt["attempts"][0]
        incomplete = terminal(base)
        del incomplete["usage"]
        diagnosed_checks = [*record["checks"][:2], {**record["checks"][2], "result": "error",
                                                     "native_diagnostic": "native_stop/provider_auth"}]
        scenarios = {
            "reason_provider_auth": ([terminal(base, "exhausted", reason="native_stop/provider_auth")], "provider_auth", False),
            "executor_provider_auth": ([terminal(base, "exhausted", record={"executor": {
                "name": "omo-native-direct", "result": "error", "native_diagnostic": "native_stop/provider_auth"}})],
                "provider_auth", False),
            "check_provider_auth": ([terminal(base, "exhausted", record={"checks": diagnosed_checks})], "provider_auth", False),
            "auth_while_running": ([{"status": "running", "reason": "provider_auth"}], "provider_auth", True),
            "auth_exception": ([ValueError("provider_auth")], "provider_auth", False),
            "other_native_diagnostic": ([terminal(base, "exhausted", record={"executor": {
                "name": "omo-native-direct", "result": "error", "native_diagnostic": "native_stop/rpc_closed"}})],
                "native_error", False),
            "native_error_status": ([{"status": "error", "reason": "native_stop/rpc_closed"}], "native_error", False),
            "interrupted_run": ([{"status": "interrupted"}], "run_interrupted", False),
            "protocol_error": ([ValueError("unknown run")], "protocol_error:ValueError", False),
            "missing_usage": ([incomplete], "incomplete_evidence", False),
            "integer_attempts": ([terminal(base, verification_receipt={**receipt, "attempts": 1})],
                                 "incomplete_evidence", False),
            "base_mismatch": ([terminal(base, verification_receipt={**receipt, "base_sha": "e" * 40})],
                              "receipt_base_mismatch", False),
            "accepted_sha_mismatch": ([terminal(base, verification_receipt={**receipt, "accepted_sha": "e" * 40})],
                                      "accepted_evidence_mismatch", False),
            "accepted_review_failed": ([terminal(base, failed={"review": "review_correctness"})],
                                       "accepted_evidence_mismatch", False),
            "exhausted_without_candidate": ([terminal(base, "exhausted", record={"candidate_sha": base})],
                                            "exhausted_without_candidate_failure", False),
            "exhausted_all_passing": ([terminal(base, "exhausted", failed={})],
                                      "exhausted_without_candidate_failure", False),
            "exhausted_only_not_run": ([terminal(base, "exhausted", failed={"held-out": "not_run"})],
                                       "exhausted_without_candidate_failure", False),
            "attempt_count_mismatch": ([terminal(base, attempt=2)], "receipt_budget_mismatch", False),
            "over_budget_attempts": ([terminal(base, attempt=2, verification_receipt={**receipt, "attempts": [record, record]})],
                                     "receipt_budget_mismatch", False),
        }
        for label, (script, halt, cancelled) in scenarios.items():
            with self.subTest(label):
                self.server.calls.clear()
                self.compare.reset_mock()
                self.server.script[self.first_job()] = script
                result, code = self.execute()
                self.assert_halted(result, code, halt)
                self.assertEqual(bool(self.server.named("job_cancel")), cancelled)

    def test_keyboard_interrupt_cancels_and_exits_nonzero(self):
        self.server.script[self.first_job()] = [{"status": "running"}, KeyboardInterrupt()]
        result, code = self.execute()
        self.assertEqual((code, result["complete"], result["halt"], result["comparison"]),
                         (130, False, "interrupted", None))
        self.assertEqual(self.server.named("job_cancel"), [{"run_id": result["runs"][0]["run_id"]}])
        self.compare.assert_not_called()

    def test_fixture_change_between_trials_stops_before_next_start(self):
        repo, done = self.repos[self.ids[0]], terminal(self.bases[self.ids[0]])
        def finish_and_dirty():
            (repo / "stray.txt").write_text("x")
            return done
        self.server.script[self.first_job()] = [{"status": "running"}, finish_and_dirty]
        result, code = self.execute()
        self.assert_halted(result, code, "fixture_or_plan_changed")


if __name__ == "__main__":
    unittest.main()
