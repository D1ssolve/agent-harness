import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from commitverdict import server
from commitverdict.controller import demo, loop
from test_omo_chat import FAKE

NATIVE_TASK = Path(__file__).resolve().parents[1] / "commitverdict/controller/native_task.py"
CALC = "package calc\n\n// Sum returns a plus b.\nfunc Sum(a, b int) int { return a - b }\n"
# Intentionally weak: a multiplying candidate also satisfies it.
WEAK_TEST = ('package calc\n\nimport "testing"\n\nfunc TestSum(t *testing.T) {\n'
             '\tif Sum(2, 2) != 4 {\n\t\tt.Fatal("Sum(2, 2) != 4")\n\t}\n}\n')
# A reviewer program that reports a location without the native reviewer's own validation.
FORGED_REVIEW = (
    "import json, os, subprocess, sys\n"
    "sha = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()\n"
    "detail = {'category': 'correctness', 'severity': 'high', 'file': 'calc.go', 'line': 4,\n"
    "          'explanation': 'Sum multiplies its operands.', 'candidate_sha': sha}\n"
    "detail.update(json.loads(sys.argv[1]))\n"
    "with open(os.environ['COMMITVERDICT_METRICS_FILE'], 'w') as out:\n"
    "    json.dump({'review_finding': 'correctness', 'review_detail': detail}, out)\n"
    "sys.exit(1)\n")


@unittest.skipUnless(shutil.which("go"), "Go is required for candidate gates")
class ReviewFindingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / "go.mod").write_text("module calc\n\ngo 1.18\n")
        (self.repo / "calc.go").write_text(CALC)
        (self.repo / "calc_test.go").write_text(WEAK_TEST)
        self.git(self.repo, "init", "-q")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "base")
        self.head = self.git(self.repo, "rev-parse", "HEAD")
        self.home = self.root / "account"
        settings = self.home / ".omo/agent/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"defaultProvider":"fixture","defaultModel":"chat"}))
        binary = self.root / "omo"
        binary.write_text("#!" + sys.executable + "\n" + FAKE)
        binary.chmod(0o700)
        spec = self.root / "spec.json"
        spec.write_text(json.dumps({"home":str(self.home), "binary":str(binary),
                                    "task":"Make Sum add its operands.", "files":["calc.go"]}))
        self.native = (sys.executable, str(NATIVE_TASK), str(spec))
        self.runs = 0

    def git(self, cwd, *args):
        return subprocess.run(["git", "-c", "user.name=fixture", "-c", "user.email=fixture@localhost", *args],
                              cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    def run_case(self, mode, reviewer=None, attempts=1):
        (self.home / "case").write_text(mode)
        (self.home / "trace").write_text("")
        go = shutil.which("go")
        policy = loop.Policy(routes=(loop.Route("native", self.native),),
                             gates=(loop.Gate("build", (go, "build", "./...")), loop.Gate("unit", (go, "test", "./..."))),
                             reviewer=loop.Gate("review", reviewer or self.native), allowed_paths=("calc.go",),
                             max_attempts=attempts, total_seconds=240, step_seconds=90)
        self.runs += 1
        self.clone = self.root / f"run-{self.runs}" / "clone"
        state = loop.run(self.repo, self.root / f"run-{self.runs}", policy)
        # The original checkout is never touched by candidates or reviewers.
        self.assertEqual((self.repo / "calc.go").read_text(), CALC)
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), self.head)
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), "")
        return state, state["verification_receipt"]

    def test_wrong_candidate_passing_weak_tests_is_rejected_at_its_location(self):
        state, receipt = self.run_case("baseline_wrong", attempts=2)
        self.assertEqual(state["status"], "exhausted")
        self.assertEqual(state["review_finding"], "correctness")
        self.assertEqual(len(receipt["attempts"]), 2)
        for attempt in receipt["attempts"]:
            self.assertEqual([(c["name"], c["result"]) for c in attempt["checks"]],
                             [("build", "pass"), ("unit", "pass"), ("review", "exit_1")])
            finding = attempt["checks"][-1]["finding"]
            self.assertEqual({k: v for k, v in finding.items() if k != "explanation"},
                             {"category":"correctness", "severity":"high", "file":"calc.go", "line":4,
                              "candidate_sha":attempt["candidate_sha"]})
            self.assertTrue(finding["explanation"].startswith("Sum must add its operands"))
            source = self.git(self.clone, "show", attempt["candidate_sha"] + ":calc.go").splitlines()
            self.assertEqual(source[finding["line"] - 1], "func Sum(a, b int) int { return a * b }")
        self.assertNotEqual(*[a["candidate_sha"] for a in receipt["attempts"]])
        # Retry feedback carries only the structured category, never explanation, location or diff.
        prompts = [t["message"] for t in map(json.loads, (self.home / "trace").read_text().splitlines())
                   if t.get("type") == "prompt"]
        briefs = [json.loads(p.splitlines()[-1]) for p in prompts if "writable_files" in p.splitlines()[-1]]
        self.assertEqual(len(briefs), 2)
        self.assertNotIn("previous_check", briefs[0])
        self.assertEqual(briefs[1]["previous_check"],
                         {"stage":"review", "check":"review", "result":"exit_1", "finding":"correctness"})
        self.assertEqual(receipt["attempts"][0]["check_feedback"], briefs[1]["previous_check"])
        for brief in briefs:
            self.assertNotIn("Sum must add", json.dumps(brief))
            self.assertNotIn("diff", brief)

    def test_malformed_review_location_fails_closed(self):
        for mode in ("baseline_legacy", "baseline_outside", "baseline_far", "baseline_unchanged",
                     "baseline_forged", "baseline_multiline"):
            with self.subTest(mode=mode):
                state, receipt = self.run_case(mode)
                self.assertEqual(state["status"], "exhausted")
                self.assertIsNone(state.get("review_finding"))
                attempt, = receipt["attempts"]
                self.assertEqual(attempt["checks"][-1], {"role":"review", "name":"review", "result":"exit_28"})
                self.assertNotIn("check_feedback", attempt)

    def test_controller_binds_reported_location_to_candidate(self):
        for case, override in (("valid", {}), ("forged_sha", {"candidate_sha":"0" * 40}),
                               ("past_end", {"line":5}), ("unchanged", {"file":"go.mod", "line":1}),
                               ("traversal", {"file":"calc.go/../calc.go"}), ("absolute", {"file":"/etc/hosts"})):
            with self.subTest(case=case):
                state, receipt = self.run_case("baseline_wrong", (sys.executable, "-c", FORGED_REVIEW,
                                                                  json.dumps(override)))
                attempt, = receipt["attempts"]
                review = attempt["checks"][-1]
                self.assertEqual(review["result"], "exit_1")
                if case == "valid":
                    self.assertEqual((review["finding"]["line"], review["finding"]["candidate_sha"]),
                                     (4, attempt["candidate_sha"]))
                    self.assertEqual(attempt["check_feedback"]["finding"], "correctness")
                else:
                    self.assertNotIn("finding", review)
                    self.assertNotIn("check_feedback", attempt)
                    self.assertIsNone(state.get("review_finding"))

    def test_valid_approval_is_accepted(self):
        state, receipt = self.run_case("baseline_accept")
        self.assertEqual(state["status"], "accepted")
        self.assertEqual(state["review_finding"], "none")
        attempt, = receipt["attempts"]
        self.assertEqual(attempt["checks"][-1], {"role":"review", "name":"review", "result":"pass"})
        self.assertEqual(receipt["accepted_sha"], attempt["candidate_sha"])
        self.assertIn("return a + b", (Path(state["worktree"]) / "calc.go").read_text())


class NativeBaselineTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("go"), "Go is required for native baseline gates")
    def test_independent_review_acceptance_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            control = root / "control"
            profile = demo.prepare(control, "baseline", native_baseline=True)
            repo = Path(json.loads(profile.read_text())["repo"])
            home = root / "account"
            settings = home / ".omo/agent/settings.json"
            settings.parent.mkdir(parents=True)
            settings.write_text(json.dumps({"defaultProvider":"fixture","defaultModel":"chat"}))
            binary = root / "omo"
            binary.write_text("#!" + sys.executable + "\n" + FAKE)
            binary.chmod(0o700)

            for case, expected in (("baseline_accept", "accepted"), ("baseline_reject", "exhausted"),
                                   ("baseline_repair", "accepted")):
                with self.subTest(case=case):
                    repairing = case == "baseline_repair"
                    if repairing:
                        spec = json.loads(profile.read_text())
                        profile.write_text(json.dumps({**spec, "native_baseline_attempts": 3}))
                    (home / "case").write_text(case)
                    (home / "trace").write_text("")
                    with patch.dict(os.environ, COMMITVERDICT_OMO_BIN=str(binary), COMMITVERDICT_OMO_HOME=str(home)):
                        job = server.call(control, "job_start", {"job":"baseline", "request_id":case})
                    args = {"run_id":job["run_id"]}
                    deadline = time.monotonic() + 90
                    while job["status"] in {"queued", "running"} and time.monotonic() < deadline:
                        time.sleep(.15)
                        job = server.call(control, "job_status", args)
                    self.assertEqual(job["status"], expected, job.get("reason"))
                    trace = [json.loads(line) for line in (home / "trace").read_text().splitlines()]
                    starts = [t for t in trace if "argv" in t]
                    self.assertEqual(len(starts), 3 if repairing else 2)
                    self.assertNotIn("--no-tools", starts[-2]["argv"])
                    self.assertIn("--no-tools", starts[-1]["argv"])
                    self.assertNotEqual(starts[-2]["cwd"], starts[-1]["cwd"])
                    self.assertNotEqual(starts[-2]["pgid"], starts[-1]["pgid"])
                    requests = [t["message"] for t in trace if t.get("type") == "prompt"]
                    self.assertEqual(len(requests), len(starts))
                    self.assertNotIn("previous_check", json.loads(requests[0].splitlines()[-1]))
                    if repairing:
                        feedback = {"stage":"gate", "check":"arithmetic-form", "result":"exit_1"}
                        self.assertEqual(json.loads(requests[1].splitlines()[-1])["previous_check"], feedback)
                        receipt = job["verification_receipt"]
                        first, second = receipt["attempts"]
                        self.assertEqual(first["check_feedback"], feedback)
                        self.assertEqual(receipt["accepted_sha"], second["candidate_sha"])
                        self.assertNotEqual(first["candidate_sha"], receipt["accepted_sha"])
                    payload = json.loads(requests[-1].splitlines()[-1])
                    self.assertIn("+func Sum", payload["diff"])
                    self.assertEqual([(c["name"], c["result"]) for c in payload["checks"]],
                                     [(k, "pass") for k in ("arithmetic-form", "build", "unit", "static-analysis")])
                    self.assertEqual(job["review_finding"], "none" if expected == "accepted" else "correctness")
                    if case == "baseline_reject":
                        attempt = job["verification_receipt"]["attempts"][-1]
                        finding = attempt["checks"][-1]["finding"]
                        self.assertEqual((finding["file"], finding["candidate_sha"]), ("calc.go", attempt["candidate_sha"]))
                    self.assertEqual(bool(job["commit"]), expected == "accepted")
                    self.assertEqual(job["usage"]["total"], 7 * len(starts))
                    state = json.loads((control / "runs" / job["run_id"] / "run/state.json").read_text())
                    routes = [e["metrics"]["route"] for e in state["events"]
                              if e["stage"] in ("executor_result", "review_result")]
                    self.assertEqual(routes, [{"provider":"fixture","model":"chat"}] * len(starts))
                    self.assertIsNone(job["cost"])
                    self.assertEqual((repo / "calc.go").read_text(), demo.BASE)
