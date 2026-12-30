"""Cross-task registry draft exercised through the user-facing CLI."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


class RegressionDraftTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.base = self.commit("initial")
        self.bad = self.commit("wrong")
        self.good = self.commit("correct")
        self.profile = self.root / "profile.json"
        self.data = {
            "allowed_paths": ["answer"],
            "gates": [self.gate("behavior", "from pathlib import Path; raise SystemExit(Path('answer').read_text().strip() != 'correct')")],
            "reviewer": self.gate("review", "pass"),
            "verification": {"spec": {"goal": "First task", "criteria": ["Produce correct answer"]},
                             "invariants": [{"id": "REG-1", "criterion": 1, "check": "behavior",
                                             "example": {"input": 1, "expected": "correct",
                                                         "observations": {"exit_1": "private observation"}}}]}}
        self.profile.write_text(json.dumps(self.data))
        self.counter = 0

    def gate(self, name, code):
        return {"name": name, "argv": [sys.executable, "-I", "-c", code]}

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=test@localhost", *args],
                              cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, text):
        (self.repo / "answer").write_text(text)
        self.git("add", "answer")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def invoke(self, *args):
        run = subprocess.run([sys.executable, "-m", "commitverdict", *map(str, args)], check=False,
                             capture_output=True, text=True, timeout=60)
        return run.returncode, json.loads(run.stdout or run.stderr)

    def verify(self, candidate, *, base=None):
        self.counter += 1
        self.output = self.root / f"run-{self.counter}"
        return self.invoke("verify", "--base", base or self.base, "--candidate", candidate, "--repo", self.repo,
                           "--profile", self.profile, "--output", self.output, "--trust-host")

    def draft(self, receipt, registry, invariant="REG-1"):
        return self.invoke("regression-draft", "--repo", self.repo, "--profile", self.profile,
                           "--receipt", receipt, "--invariant", invariant, "--output", registry)

    def test_failure_to_draft_and_later_task_rechecks_independent_regression(self):
        code, bad = self.verify(self.bad)
        self.assertEqual(code, 1, bad)
        self.assertEqual(bad["attempts"][0]["checks"][0]["result"], "exit_1")
        self.assertEqual(bad["counterexamples"][0]["example"]["actual"], "private observation")
        # A failed receipt's example is untrusted. Change it without changing
        # the structural gate evidence: the draft must use only the profile.
        bad["counterexamples"][0]["example"] = {"input": "hidden test", "expected": "stolen"}
        source = self.output / "receipt.json"
        source.write_text(json.dumps(bad))
        registry = self.root / "regression.json"
        code, draft = self.draft(source, registry)
        self.assertEqual(code, 0, draft)
        self.assertTrue(draft["not_activated"])
        self.assertTrue(draft["review_required"])
        raw = registry.read_bytes()
        self.assertEqual(stat.S_IMODE(registry.stat().st_mode), 0o600)
        self.assertEqual(sha256(raw).hexdigest(), draft["registry_sha256"])
        self.assertNotIn(b"hidden test", raw)
        self.assertNotIn(b"stolen", raw)
        self.assertNotIn(b"private observation", raw)
        self.assertEqual(json.loads(raw)["invariants"][0]["example"], {"input": 1, "expected": "correct"})
        self.assertEqual(self.draft(source, registry)[0], 2)  # exclusive output
        self.assertEqual(registry.read_bytes(), raw)

        # A different task with a different criterion, current base and work.
        # Its local gate deliberately just validates newline formatting: both
        # candidates pass this visible check. The reviewed pinned registry now
        # requires the old independent behavior gate to reject the recurrence.
        second_bad = self.commit("wrong\n")
        second_good = self.commit("correct\n")
        self.data["gates"].insert(0, self.gate("format", "from pathlib import Path; raise SystemExit(not Path('answer').read_text().endswith('\\n'))"))
        self.data["verification"] = {
            "spec": {"goal": "Second task", "criteria": ["Add trailing newline"]},
            "invariants": [{"id": "TASK-2", "criterion": 1, "check": "format"}],
            "registry": {"path": str(registry), "sha256": draft["registry_sha256"]}}
        self.profile.write_text(json.dumps(self.data))
        code, rejected = self.verify(second_bad, base=self.good)
        self.assertEqual(code, 1, rejected)
        self.assertEqual([(c["name"], c["result"]) for c in rejected["attempts"][0]["checks"]],
                         [("format", "pass"), ("behavior", "exit_1"), ("review", "not_run")])
        self.assertEqual(rejected["unverified_properties"], ["REG-1"])
        code, accepted = self.verify(second_good, base=self.good)
        self.assertEqual(code, 0, accepted)
        self.assertEqual(accepted["accepted_sha"], second_good)
        self.assertEqual(accepted["registry_sha256"], draft["registry_sha256"])
        registry.write_bytes(raw + b" ")
        code, mismatch = self.verify(second_good, base=self.good)
        self.assertEqual(code, 2)
        self.assertEqual(mismatch["reason"], "registry_mismatch")

    def test_not_a_generic_failure_or_fabricated_gate_observation(self):
        code, bad = self.verify(self.bad)
        self.assertEqual(code, 1)
        source = self.output / "receipt.json"
        for idx, mutator in enumerate([
            lambda d: d.update(verification_sha256="0" * 64),
            lambda d: d.update(decision="accepted", accepted_sha=self.bad),
            lambda d: d.update(requested_candidate=self.good),
            lambda d: d["attempts"][0]["checks"][0].update(result="exit_3", status="unknown"),
            lambda d: d["attempts"][0]["checks"].pop(),
            lambda d: d["attempts"][0].update(changed_paths=["unapproved"]),
            lambda d: d["attempts"][0].update(rollback_reason="time_budget"),
        ]):
            changed = deepcopy(bad)
            mutator(changed)
            source.write_text(json.dumps(changed))
            target = self.root / f"refused-{idx}"
            self.assertEqual(self.draft(source, target)[0], 2)
            self.assertFalse(target.exists())
        source.write_text(json.dumps(bad))
        target = self.root / "unknown"
        self.assertEqual(self.draft(source, target, "unapproved")[0], 2)
        self.assertFalse(target.exists())

    def test_refuse_receipt_or_output_inside_candidate_and_symlink(self):
        code, bad = self.verify(self.bad)
        self.assertEqual(code, 1)
        source = self.output / "receipt.json"
        target = self.repo / "do-not-write.json"
        self.assertEqual(self.draft(source, target)[0], 2)
        self.assertFalse(target.exists())
        (self.repo / "receipt.json").write_text(json.dumps(bad))
        self.assertEqual(self.draft(self.repo / "receipt.json", self.root / "draft.json")[0], 2)
        symlink = self.root / "link"
        symlink.symlink_to(self.root / "new-private-file")
        self.assertEqual(self.draft(source, symlink)[0], 2)
        self.assertFalse((self.root / "new-private-file").exists())
