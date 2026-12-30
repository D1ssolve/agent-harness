"""Contracts shared by the Python API and the command line."""
from hashlib import sha256
import json
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from commitverdict.external import Change, verify


class ExternalAPITests(unittest.TestCase):
    def test_demo_uses_no_server_or_executor(self):
        code = """
import sys
from commitverdict.demo import run
result = run()
if not result["passed"] or any(name in sys.modules for name in
                               ("commitverdict.cli", "commitverdict.server", "commitverdict.executors")):
    raise SystemExit("unexpected dependencies or failed demo")
"""
        subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                       check=True, timeout=60)

    def test_demo_summary_and_json_bind_the_observed_commits(self):
        base = [sys.executable, "-m", "commitverdict", "demo"]
        result = subprocess.run(base, check=True, capture_output=True, text=True, timeout=60)
        data = json.loads(result.stdout)
        bad, good = data["trials"]
        self.assertTrue(data["passed"])
        self.assertEqual(bad["decision"], "exhausted")
        self.assertEqual(bad["checks"]["visible"], "pass")
        self.assertEqual(bad["checks"]["held-out"], "exit_1")
        self.assertNotIn("accepted_sha", bad)
        self.assertEqual(good["decision"], "accepted")
        self.assertEqual(good["requested_sha"], good["accepted_sha"])
        self.assertEqual(good["audit"], "consistent")
        for trial in data["trials"]:
            self.assertRegex(trial["requested_sha"], r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
        summary = subprocess.run(base + ["--summary"], check=True, capture_output=True,
                                 text=True, timeout=60).stdout
        self.assertIn("visible=pass; held-out=exit_1", summary)
        self.assertIn("verdict=exhausted", summary)
        self.assertIn("verdict=accepted", summary)
        self.assertIn("audit=consistent", summary)
        self.assertIn("Demo PASS (not a live agent run)", summary)
        sha = re.findall(r"SHA:\s*([0-9a-f]+)", summary)
        self.assertEqual(len(sha), 3)
        self.assertEqual(sha[1], sha[2])

    def test_exactly_one_source(self):
        for change in [Change(base="b"), Change(base="b", candidate="c", patch=Path("absent"))]:
            with self.assertRaisesRegex(ValueError, "expected_one_change"):
                change.snapshot()

    def test_patch_identity_matches_the_bytes_used(self):
        with tempfile.TemporaryDirectory() as temp:
            patch = Path(temp) / "candidate.patch"
            patch.write_bytes(b"first\r\n")
            change = Change(base="b", patch=patch)
            identity, snapshot = change.snapshot()
            patch.write_bytes(b"next\n")
            self.assertEqual(snapshot, b"first\r\n")
            self.assertEqual(identity, {"base": "b", "patch_sha256": sha256(snapshot).hexdigest()})
            self.assertNotEqual(change.snapshot()[0], identity)

    def test_unsandboxed_execution_requires_explicit_consent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo = root / "src"
            repo.mkdir()
            profile = root / "profile.json"
            profile.write_text('{"verification":{"spec":{}}}')
            change = Change(base="0" * 40, candidate="1" * 40)
            for options in ({}, {"trust_host": "false"}, {"trust_host": 1}):
                with self.assertRaisesRegex(ValueError, "explicit_host_trust_required"):
                    verify(change, repo=repo, profile=profile, output=root / "result", **options)
                self.assertFalse((root / "result").exists())
