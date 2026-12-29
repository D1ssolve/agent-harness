"""Contracts shared by the Python API and the command line."""
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from axios.external import Change, verify


class ExternalAPITests(unittest.TestCase):
    def test_demo_uses_no_server_or_executor(self):
        code = """
import sys
from axios.demo import run
result = run()
if not result["passed"] or any(name in sys.modules for name in
                               ("axios.cli", "axios.server", "axios.executors")):
    raise SystemExit("unexpected dependencies or failed demo")
"""
        subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                       check=True, timeout=60)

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
