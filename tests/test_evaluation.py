import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from harness.controller.loop import Gate, Policy, Route, run
from harness.evaluation.__main__ import audit, candidate_files, export_case, fingerprint, render_checks
from harness.evaluation.cases import CASES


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

    def test_controller_uses_held_out_results_not_executor_claims(self):
        case = next(c for c in CASES if c.id == "idempotent-count")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "source"
            repo.mkdir()
            for name, contents in candidate_files(case).items():
                (repo / name).write_text(contents)
            args = ["git", "-c", "core.hooksPath=/dev/null",
                    "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost"]
            for cmd in (["init", "-q"], ["add", "."], ["commit", "-qm", case.id]):
                subprocess.run(args + cmd, cwd=repo, check=True)
            # Acceptance runs outside the candidate tree and imports the chosen
            # version of solution.py from the clean, gate-specific checkout.
            held_out = root / "check.py"
            held_out.write_text("import sys\nfrom pathlib import Path\n"
                                "sys.path.insert(0, str(Path.cwd()))\n"
                                + render_checks(case.held_out)
                                + "\nif __name__ == '__main__':\n    unittest.main()\n")
            visible = Gate("visible", (sys.executable, "-m", "unittest", "test_visible"))
            hidden = Gate("held-out", (sys.executable, "-I", str(held_out)))
            for label, candidate, expected in (("wrong", case.buggy + "\n# still wrong", "exhausted"),
                                                ("reference", case.reference, "accepted")):
                with self.subTest(label=label):
                    edit = "from pathlib import Path; Path('solution.py').write_text(" + repr(candidate + "\n") + ")"
                    policy = Policy((Route("fixture", (sys.executable, "-I", "-c", edit)),),
                                    (visible, hidden), Gate("review", hidden.argv),
                                    ("solution.py",), max_attempts=1, step_seconds=5, total_seconds=30)
                    state = run(repo, root / label, policy)
                    self.assertEqual(state["status"], expected, state.get("reason"))
                    receipt = state["verification_receipt"]
                    results = [c["result"] for c in receipt["attempts"][0]["checks"]]
                    self.assertEqual(results, ["pass", "pass", "pass"] if expected == "accepted"
                                     else ["pass", "exit_1", "not_run"])
                    self.assertEqual((repo / "solution.py").read_text(), case.buggy + "\n")
