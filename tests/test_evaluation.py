from copy import deepcopy
import json
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from harness.evaluation.corpus import audit, candidate_files, export_case, fingerprint
from harness.evaluation.cases import CASES
from harness.evaluation.paired import compare_reports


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
            [sys.executable, "-m", "harness.evaluation", "run", "--case", "idempotent-count"],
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

    def test_run_paired_alternates_order_and_rejects_duplicate_cases(self):
        repo = Path(__file__).resolve().parents[1]
        first, second = CASES[0], CASES[1]
        result = subprocess.run(
            [sys.executable, "-m", "harness.evaluation", "run-paired", "--case", second.id, "--case", first.id],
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
            [sys.executable, "-m", "harness.evaluation", "run-paired", "--case", first.id, "--case", first.id],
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
