from copy import deepcopy
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid

from commitverdict.evaluation.corpus import audit, candidate_files, export_case, fingerprint
from commitverdict.evaluation.cases import CASES
from commitverdict.evaluation.failure_trends import MAX_RUN_ENTRIES, MAX_STATE_BYTES, TrendError, summarize
from commitverdict.evaluation.paired import compare_reports


class EvaluationCorpusTests(unittest.TestCase):
    def test_all_fixtures_have_valid_controls(self):
        self.assertTrue(10 <= len(CASES) <= 20)
        self.assertEqual(len({case.id for case in CASES}), len(CASES))
        self.assertEqual(len({fingerprint(case) for case in CASES}), len(CASES))
        for case in CASES:
            with self.subTest(case=case.id):
                self.assertRegex(case.id, re.compile(r"^[a-z][a-z0-9-]+$"))
                self.assertEqual(set(candidate_files(case)), {"solution.py", "test_visible.py"})
                row = audit(case)
                self.assertTrue(row["verified"], row)

    def test_export_keeps_acceptance_and_reference_out_of_candidate(self):
        case = CASES[0]
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "fixture"
            export_case(case, dest)
            self.assertEqual({path.name for path in dest.iterdir()},
                             {"solution.py", "test_visible.py", "TASK.md"})
            for name, contents in candidate_files(case).items():
                self.assertEqual((dest / name).read_text(), contents)
            with self.assertRaises(FileExistsError):
                export_case(case, dest)

    def test_runner_uses_real_controller_and_rejects_incomplete_control(self):
        result = subprocess.run(
            [sys.executable, "-m", "commitverdict.evaluation", "run", "--case", "idempotent-count"],
            cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True,
            check=True, timeout=45,
        )
        report = json.loads(result.stdout)
        self.assertEqual(report["mode"], "offline-controls")
        self.assertTrue(report["controls_passed"])
        self.assertTrue(report["source_repos_unchanged"])
        self.assertFalse(report["model_used"])
        case = next(c for c in CASES if c.id == "idempotent-count")
        wrong, right = report["trials"]
        for row in (wrong, right):
            self.assertEqual(row["fixture_sha256"], fingerprint(case))
            self.assertEqual((row["attempts"], row["interventions"], row["usage"], row["cost"]),
                             (1, 0, None, None))
        rejected, accepted = [row["verification_receipt"] for row in (wrong, right)]
        self.assertEqual(rejected["base_sha"], accepted["base_sha"])
        self.assertIsNone(rejected["accepted_sha"])
        self.assertIsNotNone(accepted["accepted_sha"])
        self.assertEqual([c["result"] for c in rejected["attempts"][0]["checks"]],
                         ["pass", "exit_1", "not_run"])
        self.assertEqual([c["result"] for c in accepted["attempts"][0]["checks"]],
                         ["pass", "pass", "pass"])
        self.assertEqual((wrong["terminal_stage"], right["terminal_stage"]), ("held-out", "fixture-review"))
        self.assertEqual((report["comparisons"]["wrong"]["accepted"], report["comparisons"]["reference"]["accepted"]),
                         (0, 1))

    def test_paired_report_uses_the_same_cases_and_never_imputes_cost(self):
        def row(case, name, decision, cost):
            return {"case": case, "fixture_sha256": "a" * 64, "configuration": name,
                    "elapsed_seconds": 1, "attempts": 1, "interventions": 0, "cost": cost,
                    "decision": decision, "terminal_stage": "held-out", "verification_receipt": {
                        "base_sha": "b" * 40, "decision": decision,
                        "accepted_sha": "c" * 40 if decision == "accepted" else None}}
        report = {"version": 1, "mode": "offline-controls", "model_used": False,
                  "budget": {"max_attempts": 1}, "reviewer": "fixture-review",
                  "trials": [row("beta", "A", "exhausted", 0.06), row("alpha", "A", "exhausted", None),
                             row("alpha", "B", "accepted", 0.03), row("beta", "B", "accepted", 0.02)]}
        comparison = compare_reports(report, report, "A", "B")
        self.assertEqual((comparison["left"]["accepted"], comparison["right"]["accepted"]), (0, 2))
        self.assertEqual((comparison["paired_cases"], comparison["paired_cost_observations"]), (2, 1))
        self.assertEqual(comparison["cost_delta_right_minus_left"], -0.04)
        self.assertEqual(comparison["time_to_acceptance"], {
            "paired_cases": 0, "left_median_seconds": None, "right_median_seconds": None,
            "median_paired_delta_seconds": None,
        })
        self.assertEqual((comparison["left"]["cost_on_paired_observations"],
                          comparison["right"]["cost_on_paired_observations"]), (0.06, 0.02))
        self.assertEqual((comparison["accepted_delta"], comparison["median_seconds_delta"],
                          comparison["interventions_delta"]), (2, 0, 0))
        self.assertEqual([r["case"] for r in comparison["pairs"]], ["alpha", "beta"])
        self.assertIsNone(comparison["pairs"][0]["cost_delta_right_minus_left"])
        for variant, message in (("fixture", "fixture or base"), ("duplicate", "duplicate"),
                                 ("missing", "case sets"), ("budget", "budget"), ("receipt", "trial evidence")):
            with self.subTest(variant=variant):
                other = deepcopy(report)
                if variant == "fixture":
                    other["trials"][2]["fixture_sha256"] = "d" * 64
                elif variant == "duplicate":
                    other["trials"].append(other["trials"][2])
                elif variant == "missing":
                    del other["trials"][2]
                elif variant == "budget":
                    other["budget"]["max_attempts"] = 2
                else:
                    del other["trials"][2]["verification_receipt"]["accepted_sha"]
                with self.assertRaisesRegex(ValueError, message):
                    compare_reports(report, other, "A", "B")

    def test_time_to_acceptance_uses_only_common_successes_and_paired_deltas(self):
        trials = []
        cases = [
            ("one", ("accepted", 10), ("accepted", 4)),
            ("two", ("accepted", 20), ("accepted", 100)),
            ("three", ("accepted", 30), ("accepted", 23)),
            ("left", ("accepted", 51), ("failed", 0.2)),
            ("right", ("exhausted", 0.1), ("accepted", 1)),
            ("neither", ("failed", 0.1), ("cancelled", 0.2)),
        ]
        for case, *sides in cases:
            for config, (decision, elapsed) in zip(("A", "B"), sides):
                trials.append({
                    "case": case, "configuration": config, "fixture_sha256": "a" * 64,
                    "decision": decision, "elapsed_seconds": elapsed,
                    "attempts": 1, "interventions": 0,
                    "verification_receipt": {
                        "base_sha": "b" * 40, "decision": decision,
                        "accepted_sha": "c" * 40 if decision == "accepted" else None,
                    },
                })
        report = {"version": 1, "mode": "offline-controls", "model_used": False,
                  "reviewer": "fixture-review", "budget": {"max_attempts": 1}, "trials": trials}
        comparison = compare_reports(report, report, "A", "B")
        self.assertEqual(comparison["acceptance_outcomes"], {
            "both_accepted": 3, "left_only": 1, "right_only": 1, "neither_accepted": 1,
        })
        self.assertEqual(comparison["time_to_acceptance"], {
            "paired_cases": 3, "left_median_seconds": 20, "right_median_seconds": 23,
            "median_paired_delta_seconds": -6,
        })

    def test_run_paired_alternates_order_and_rejects_duplicate_cases(self):
        repo = Path(__file__).resolve().parents[1]
        first, second = CASES[0], CASES[1]
        result = subprocess.run(
            [sys.executable, "-m", "commitverdict.evaluation", "run-paired", "--case", second.id, "--case", first.id],
            cwd=repo, text=True, capture_output=True, check=True, timeout=90,
        )
        output = json.loads(result.stdout)
        self.assertTrue(output["controls_passed"])
        self.assertEqual(output["execution_order"], [{"case": first.id, "order": ["wrong", "reference"]},
                                                     {"case": second.id, "order": ["reference", "wrong"]}])
        report = output["report"]
        self.assertFalse(report["model_used"])
        self.assertTrue(report["source_repos_unchanged"])
        self.assertEqual([(row["case"], row["configuration"]) for row in report["trials"]],
                         [(first.id, "wrong"), (first.id, "reference"),
                          (second.id, "reference"), (second.id, "wrong")])
        for case in (first, second):
            rows = {row["configuration"]: row for row in report["trials"] if row["case"] == case.id}
            wrong, right = rows["wrong"]["verification_receipt"], rows["reference"]["verification_receipt"]
            self.assertEqual({row["fixture_sha256"] for row in rows.values()}, {fingerprint(case)})
            self.assertEqual(wrong["base_sha"], right["base_sha"])
            self.assertEqual((wrong["decision"], right["decision"]), ("exhausted", "accepted"))
            self.assertIsNone(wrong["accepted_sha"])
            self.assertEqual(right["accepted_sha"], right["attempts"][-1]["candidate_sha"])
        comparison = output["comparison"]
        self.assertEqual((comparison["paired_cases"], comparison["left"]["accepted"],
                          comparison["right"]["accepted"]), (2, 0, 2))
        self.assertEqual({(pair["left"]["decision"], pair["right"]["decision"]) for pair in comparison["pairs"]},
                         {("exhausted", "accepted")})
        self.assertEqual(set(comparison["paired_usage_observations"].values()), {0})
        self.assertEqual(set(comparison["usage_delta_right_minus_left"].values()), {None})

        duplicate = subprocess.run(
            [sys.executable, "-m", "commitverdict.evaluation", "run-paired", "--case", first.id, "--case", first.id],
            cwd=repo, text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(duplicate.returncode, 2)
        self.assertEqual(duplicate.stdout, "")
        self.assertIn("duplicate", duplicate.stderr)

    def test_paired_usage_compares_only_fields_both_sides_report(self):
        fields = ("input", "output", "cacheRead", "cacheWrite", "total")

        def row(case, name, usage="absent"):
            trial = {"case": case, "fixture_sha256": "a" * 64, "configuration": name,
                     "elapsed_seconds": 1, "attempts": 1, "interventions": 0, "cost": None,
                     "decision": "exhausted", "terminal_stage": "held-out", "verification_receipt": {
                         "base_sha": "b" * 40, "decision": "exhausted", "accepted_sha": None}}
            if usage != "absent":
                trial["usage"] = usage
            return trial

        def report(trials):
            return {"version": 1, "mode": "offline-controls", "model_used": False,
                    "budget": {"max_attempts": 1}, "reviewer": "fixture-review", "trials": trials}

        legacy = compare_reports(report([row("alpha", "A"), row("alpha", "B", None)]),
                                 report([row("alpha", "A"), row("alpha", "B", None)]), "A", "B")
        self.assertEqual(legacy["paired_usage_observations"], dict.fromkeys(fields, 0))
        self.assertEqual(legacy["usage_delta_right_minus_left"], dict.fromkeys(fields))
        self.assertEqual(legacy["left"]["usage_on_paired_observations"], dict.fromkeys(fields))
        self.assertEqual((legacy["pairs"][0]["left"]["usage"], legacy["pairs"][0]["right"]["usage"]), (None, None))
        self.assertEqual((legacy["paired_cases"], legacy["paired_cost_observations"],
                          legacy["cost_delta_right_minus_left"]), (1, 0, None))

        trials = [row("alpha", "A"), row("alpha", "B", {"input": 5, "total": 7}),
                  row("beta", "A", {"input": 10, "output": 0, "total": 12, "extra": "x"}),
                  row("beta", "B", {"input": 4, "output": 0, "cacheRead": 3, "total": 9, "note": True}),
                  row("gamma", "A", {"input": 0, "total": 0}), row("gamma", "B", {"input": 2, "output": 1})]
        comparison = compare_reports(report(trials), report(trials), "A", "B")
        self.assertEqual(comparison["paired_usage_observations"],
                         {"input": 2, "output": 1, "cacheRead": 0, "cacheWrite": 0, "total": 1})
        self.assertEqual(comparison["usage_delta_right_minus_left"],
                         {"input": -4, "output": 0, "cacheRead": None, "cacheWrite": None, "total": -3})
        self.assertEqual(comparison["left"]["usage_on_paired_observations"],
                         {"input": 10, "output": 0, "cacheRead": None, "cacheWrite": None, "total": 12})
        self.assertEqual(comparison["right"]["usage_on_paired_observations"],
                         {"input": 6, "output": 0, "cacheRead": None, "cacheWrite": None, "total": 9})
        alpha, beta, gamma = comparison["pairs"]
        self.assertEqual(alpha["usage_delta_right_minus_left"], dict.fromkeys(fields))
        self.assertIsNone(alpha["left"]["usage"])
        self.assertEqual(beta["left"]["usage"],
                         {"input": 10, "output": 0, "cacheRead": None, "cacheWrite": None, "total": 12})
        self.assertEqual(gamma["usage_delta_right_minus_left"],
                         {"input": 2, "output": None, "cacheRead": None, "cacheWrite": None, "total": None})

        for bad in (True, -1, 1.5, "3", 2**63, [1]):
            with self.subTest(bad=bad):
                usage = bad if isinstance(bad, list) else {"input": bad}
                malformed = deepcopy(trials)
                malformed[1]["usage"] = usage
                with self.assertRaisesRegex(ValueError, "usage"):
                    compare_reports(report(trials), report(malformed), "A", "B")


def _run_id(n):
    return str(uuid.UUID(int=n))


def _failure(phase, code, check=None):
    failure = {"phase": phase, "code": code, "rollback_recorded": True, "next_action": "retry"}
    if check is not None:
        failure["check"] = check
    return failure


def _attempt(n, failure=None, executor="pass", checks=(("gate", "held-out", "pass"),), **extra):
    attempt = {"attempt": n, "executor": {"name": "fixture", "result": executor},
               "checks": [{"role": role, "name": name, "result": result} for role, name, result in checks],
               **extra}
    if failure is not None:
        attempt["failure"] = failure
    return attempt


def _state(decision, attempts, status=None, **extra):
    return {"status": decision if status is None else status, "task": "SECRET-TASK", "prompt": "SECRET-PROMPT", **extra,
            "verification_receipt": {"version": 1, "decision": decision, "attempts": attempts}}


def _write(control, run_id, state):
    path = control / "runs" / run_id / "run" / "state.json"
    path.parent.mkdir(parents=True)
    if isinstance(state, dict):
        state = {**state, "run_id": run_id}
    path.write_bytes(state if isinstance(state, bytes) else json.dumps(state).encode())
    return path


class FailureTrendsTests(unittest.TestCase):
    def test_counts_each_signature_once_per_distinct_run(self):
        gate = _failure("gate", "exit_1", "held-out")
        review_auth = _failure("review", "provider_auth", "fixture-review")
        with tempfile.TemporaryDirectory() as tmp:
            control = Path(tmp)
            _write(control, _run_id(1), _state("exhausted", [_attempt(n, gate) for n in (1, 2, 3)]))
            self.assertEqual(summarize(control)["recurring"], [])
            _write(control, _run_id(2), _state("accepted", [
                _attempt(1, gate, rollback_reason="SECRET-ROLLBACK"), _attempt(2)]))
            for n in (3, 4):
                _write(control, _run_id(n), _state("failed", [
                    _attempt(1, _failure("executor", "provider_auth_required"), executor="exit_1")]))
            for n in (5, 6):
                _write(control, _run_id(n), _state("exhausted", [_attempt(1, review_auth)]))
            _write(control, _run_id(7), _state("exhausted", [_attempt(1, _failure("candidate", "scope_violation"))]))
            _write(control, _run_id(8), _state("exhausted", [
                _attempt(1, _failure("candidate", "scope_violation")),
                _attempt(2, _failure("candidate", "proposal_missing"))]))
            _write(control, _run_id(9), _state("failed", [_attempt(1, _failure("executor", "invalid_response_json"))]))
            _write(control, _run_id(10), _state("failed", [
                _attempt(1, _failure("executor", "invalid_response_shape"))]))
            _write(control, _run_id(11), _state("accepted", [_attempt(1)]))
            result = summarize(control)
        self.assertEqual(result["runs_considered"], 11)
        self.assertEqual(set(result["skipped"].values()), {0})
        self.assertEqual(result["recurring"], [
            {"bucket": "candidate", "stage": "candidate", "check": None, "reason": "scope_violation", "runs": 2},
            {"bucket": "gate", "stage": "gate", "check": "held-out", "reason": "unknown", "runs": 2},
            {"bucket": "provider_auth", "stage": "executor", "check": None, "reason": "provider_auth_required",
             "runs": 2},
            {"bucket": "provider_auth", "stage": "review", "check": "fixture-review",
             "reason": "provider_auth", "runs": 2}])

    def test_legacy_receipts_use_known_results_without_inventing_reasons(self):
        held_out = (("gate", "visible", "pass"), ("gate", "held-out", "exit_1"))
        review = (("gate", "visible", "pass"), ("review", "fixture-review", "exit_1"))
        not_run = (("gate", "visible", "not_run"),)

        def legacy(executor="pass", checks=not_run, native=None, check_native=None):
            attempt = _attempt(1, executor=executor, checks=checks)
            if native is not None:
                attempt["executor"]["native_diagnostic"] = {"code": native, "message": "SECRET-NATIVE"}
            if check_native is not None:
                attempt["checks"][-1]["native_diagnostic"] = {"code": check_native, "message": "SECRET-NATIVE"}
            return _state("exhausted", [attempt])

        states = [legacy(checks=held_out, check_native="provider_auth"), legacy(checks=held_out),
                  legacy("exit_1", native="provider_quota"), legacy("exit_1", native="provider_quota"),
                  legacy("exit_1", native="sk-SECRET"), legacy("exit_2"),
                  legacy(checks=review, check_native="rpc_eof"), legacy(checks=review, check_native="rpc_eof"),
                  legacy("mystery", checks=(("gate", "visible", "mystery"),)),
                  _state("exhausted", [_attempt(1, _failure("gate", "source_changed", "held-out"))])]
        del states[0]["verification_receipt"]["version"]
        with tempfile.TemporaryDirectory() as tmp:
            control = Path(tmp)
            for n, state in enumerate(states, 1):
                _write(control, _run_id(n), state)
            result = summarize(control)
        self.assertEqual(result["runs_considered"], 10)
        self.assertEqual(result["recurring"], [
            {"bucket": "executor", "stage": "executor", "check": None, "reason": "unknown", "runs": 2},
            {"bucket": "gate", "stage": "gate", "check": "held-out", "reason": "unknown", "runs": 2},
            {"bucket": "infrastructure", "stage": "review", "check": "fixture-review", "reason": "rpc_eof",
             "runs": 2},
            {"bucket": "provider", "stage": "executor", "check": None, "reason": "provider_quota", "runs": 2}])

    def test_skips_unsafe_active_and_malformed_snapshots_and_redacts_cli_output(self):
        attempt = _attempt(1, _failure("gate", "sk-SECRET-CODE", "EVIL check; rm -rf"),
                           rollback_reason="SECRET-ROLLBACK", check_feedback="SECRET-FEEDBACK")
        attempt["executor"]["native_diagnostic"] = "SECRET-DIAG"
        state = _state("exhausted", [attempt], log="SECRET-LOG")

        def snapshot(root):
            return sorted((os.path.relpath(os.path.join(parent, name), root),
                           os.lstat(os.path.join(parent, name)).st_mtime_ns)
                          for parent, dirs, files in os.walk(root) for name in dirs + files)

        with tempfile.TemporaryDirectory() as tmp:
            control = Path(tmp) / "control"
            runs = control / "runs"
            first = _write(control, _run_id(1), state)
            second = _write(control, _run_id(2), state)
            _write(control, _run_id(3), first.read_bytes())
            _write(control, _run_id(0xAB).upper(), state)
            _write(control, _run_id(0xCD).replace("-", ""), state)
            for name in ("notes", "bad\nname", "\u0660" * 8 + "-0000-0000-0000-000000000001"):
                (runs / name).mkdir()
            (runs / _run_id(4)).symlink_to(runs / _run_id(1), target_is_directory=True)
            (runs / _run_id(5) / "run").mkdir(parents=True)
            (runs / _run_id(5) / "run" / "state.json").symlink_to(second)
            _write(control, _run_id(6), b"{")
            _write(control, _run_id(7), b" " * (MAX_STATE_BYTES + 1))
            (runs / _run_id(8)).mkdir()
            _write(control, _run_id(9), _state("exhausted", [attempt], status="running"))
            (runs / _run_id(10) / "run" / "state.json").mkdir(parents=True)
            _write(control, _run_id(11), [])
            _write(control, _run_id(12), {"status": "failed", "verification_receipt": {
                "version": 1, "decision": "failed", "attempts": "x"}})
            _write(control, _run_id(13), _state("exhausted", [attempt], status="accepted"))
            result = summarize(control)
            before = snapshot(control)
            outputs = [subprocess.run(
                [sys.executable, "-m", "commitverdict.evaluation", "failure-trends", "--control", str(control)],
                cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True, check=True, timeout=30,
            ).stdout for _ in range(2)]
            self.assertEqual(snapshot(control), before)
            missing = subprocess.run(
                [sys.executable, "-m", "commitverdict.evaluation", "failure-trends", "--control", str(Path(tmp) / "absent")],
                cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True, timeout=30)
        self.assertEqual(result, {
            "version": 1, "runs_considered": 2,
            "skipped": {"active": 1, "duplicate": 1, "invalid": 4, "missing": 1, "oversize": 1, "rejected": 8},
            "recurring": [{"bucket": "gate", "stage": "gate", "check": "unrecognized", "reason": "unknown",
                           "runs": 2}]})
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(json.loads(outputs[0]), result)
        for leak in ("SECRET", "EVIL", "rm -rf", tmp, "state.json", *(_run_id(n) for n in range(1, 14))):
            self.assertNotIn(leak, outputs[0])
        self.assertEqual((missing.returncode, missing.stdout), (2, ""))
        self.assertIn("control directory", missing.stderr)
        self.assertNotIn(tmp, missing.stderr)

    def test_scan_is_bounded_and_refuses_symlinked_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp) / "control" / "runs"
            runs.mkdir(parents=True)
            for n in range(MAX_RUN_ENTRIES):
                (runs / f"x{n}").touch()
            self.assertEqual(summarize(runs.parent)["skipped"]["rejected"], MAX_RUN_ENTRIES)
            link = Path(tmp) / "link"
            link.symlink_to(runs.parent, target_is_directory=True)
            (runs / "extra").touch()
            for control, message in ((runs.parent, f"more than {MAX_RUN_ENTRIES} entries"), (link, "not a real")):
                with self.subTest(message=message), self.assertRaisesRegex(TrendError, message) as caught:
                    summarize(control)
                self.assertNotIn(tmp, str(caught.exception))
