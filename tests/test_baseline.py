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

            for case, expected in (("baseline_accept", "accepted"), ("baseline_reject", "exhausted")):
                with self.subTest(case=case):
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
                    self.assertEqual(len(starts), 2)
                    self.assertNotIn("--no-tools", starts[0]["argv"])
                    self.assertIn("--no-tools", starts[1]["argv"])
                    self.assertNotEqual(starts[0]["cwd"], starts[1]["cwd"])
                    self.assertNotEqual(starts[0]["pgid"], starts[1]["pgid"])
                    requests = [t["message"] for t in trace if t.get("type") == "prompt"]
                    self.assertEqual(len(requests), 2)
                    payload = json.loads(requests[1].splitlines()[-1])
                    self.assertIn("+func Sum", payload["diff"])
                    self.assertEqual([(c["name"], c["result"]) for c in payload["checks"]],
                                     [(k, "pass") for k in ("arithmetic-form", "build", "unit", "static-analysis")])
                    self.assertEqual(job["review_finding"], "none" if expected == "accepted" else "correctness")
                    self.assertEqual(bool(job["commit"]), expected == "accepted")
                    self.assertEqual(job["usage"]["total"], 14)
                    state = json.loads((control / "runs" / job["run_id"] / "run/state.json").read_text())
                    routes = [e["metrics"]["route"] for e in state["events"]
                              if e["stage"] in ("executor_result", "review_result")]
                    self.assertEqual(routes, [{"provider":"fixture","model":"chat"}] * 2)
                    self.assertIsNone(job["cost"])
                    self.assertEqual((repo / "calc.go").read_text(), demo.BASE)
