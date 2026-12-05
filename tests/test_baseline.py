import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from harness import server
from harness.controller import demo
from test_omo_chat import FAKE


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
                    with patch.dict(os.environ, HARNESS_OMO_BIN=str(binary), HARNESS_OMO_HOME=str(home)):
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
                    self.assertEqual(bool(job["commit"]), expected == "accepted")
                    self.assertEqual(job["usage"]["total"], 7 * len(starts))
                    state = json.loads((control / "runs" / job["run_id"] / "run/state.json").read_text())
                    routes = [e["metrics"]["route"] for e in state["events"]
                              if e["stage"] in ("executor_result", "review_result")]
                    self.assertEqual(routes, [{"provider":"fixture","model":"chat"}] * len(starts))
                    self.assertIsNone(job["cost"])
                    self.assertEqual((repo / "calc.go").read_text(), demo.BASE)
