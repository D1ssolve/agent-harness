"""Language-independent calibration and reviewed regression carry-forward."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from commitverdict import external, regressions
from commitverdict.omo import contract_evidence as evidence, docker_runner as dr

TEST = "answer-invariant"


def record(outcome, name=TEST):
    return json.dumps({"protocol": "commitverdict-test-v1", "test": name, "outcome": outcome})


class ContractEvidence(unittest.TestCase):
    def test_strict_named_result(self):
        for code, text, expected in [
                (0, record("pass"), "pass"), (1, record("fail"), "docker_test_failed"),
                (2, record("error"), "docker_adapter_error"),
                (1, "", "docker_evidence_invalid"), (0, "", "docker_evidence_invalid"),
                (1, record("fail", "other"), "docker_evidence_invalid"),
                (0, record("fail"), "docker_evidence_invalid"),
                (1, record("skip"), "docker_evidence_invalid"),
                (1, "candidate output\n" + record("fail"), "docker_evidence_invalid"),
                (1, record("fail")[:-1] + ', "outcome":"fail"}', "docker_evidence_invalid")]:
            self.assertEqual(evidence.classify(dr.ContainerResult(code, text), TEST), expected)


class DockerContractCalibration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.base = self.commit("initial")
        self.bad = self.commit("wrong")
        self.good = self.commit("correct")
        self.error = self.commit("adapter-error")
        self.absent = self.commit("missing-test")
        self.profile = self.root / "profile.json"
        # Trusted profile gate, not a script supplied by the incoming candidate.
        adapter = """from pathlib import Path
import json
value = Path('answer').read_text()
if value == 'missing-test':
    raise SystemExit(0)
outcome, code = ('pass', 0) if value == 'correct' else ('error', 2) if value == 'adapter-error' else ('fail', 1)
print(json.dumps({'protocol':'commitverdict-test-v1','test':'answer-invariant','outcome':outcome}))
raise SystemExit(code)
"""
        self.data = {"allowed_paths": ["answer"], "isolation": "docker",
                     "docker_verifier": {"context": "default", "image_id": "sha256:" + "a"*64,
                                         "contract_tests": {"behavior": TEST}},
                     "gates": [{"name": "behavior", "argv": ["/usr/local/bin/python3", "-I", "-c", adapter]}],
                     "reviewer": {"name": "review", "argv": ["/bin/true"]},
                     "verification": {"spec": {"goal": "Answer", "criteria": ["Correct answer"]},
                         "invariants": [{"id": "INV", "criterion": 1, "check": "behavior",
                                         "example": {"input": 1, "expected": "correct",
                                             "observations": {"docker_test_failed": "wrong"}}}]}}
        self.save()

    def save(self):
        self.profile.write_text(json.dumps(self.data))

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Fixture", "-c", "user.email=test@localhost",
                                        *args], cwd=self.repo, text=True).strip()

    def commit(self, value):
        (self.repo / "answer").write_text(value)
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def verify(self, sha, name):
        return external.verify(external.Change(base=self.base, candidate=sha), profile=self.profile,
                               repo=self.repo, output=self.root / name)

    def calibrate(self, bad, folder):
        return external.calibrate(profile=self.profile, repo=self.repo, output=self.root / folder,
            base=self.base, bad=bad, good=self.good, expect_failure="behavior")

    def run_controls(self):
        self.assertTrue(self.calibrate(self.bad, "calibrate")["passed"])
        bad = self.verify(self.bad, "bad")
        self.assertEqual(bad["counterexamples"][0]["example"]["actual"], "wrong")
        self.assertIsNone(bad["accepted_sha"])
        registry = self.root / "registry.json"
        result = regressions.draft(profile=self.profile, receipt=self.root/"bad/receipt.json",
                                   repo=self.repo, invariant="INV", output=registry)
        self.assertTrue(result["review_required"])
        self.assertNotIn("observations", registry.read_text())
        for sha, name, expected in ((self.error, "error", "docker_adapter_error"),
                                     (self.absent, "absent", "docker_evidence_invalid")):
            receipt = self.verify(sha, name)
            self.assertEqual(receipt["attempts"][0]["checks"][0]["result"], expected)
            self.assertEqual(receipt["counterexamples"], [])
            self.assertIsNone(receipt["accepted_sha"])
            with self.assertRaisesRegex(ValueError, "not_observed_regression"):
                regressions.draft(profile=self.profile, receipt=self.root/name/"receipt.json",
                   repo=self.repo, invariant="INV", output=self.root/(name+".json"))

    def mock_step(self, root, **kwargs):
        if kwargs["argv"][0] == "/bin/true":
            return dr.ContainerResult(0, "")
        value = (root/"work/answer").read_text()
        commands = {"correct": (0, record("pass")), "wrong": (1, record("fail")),
                    "adapter-error": (2, record("error")), "missing-test": (0, "")}
        return dr.ContainerResult(*commands[value])

    def test_mock_controls(self):
        with mock.patch.object(dr, "check_available"), mock.patch.object(dr, "supervised", side_effect=self.mock_step):
            self.run_controls()
        self.data["docker_verifier"].pop("contract_tests")
        self.save()
        with self.assertRaisesRegex(ValueError, "docker_calibration_requires_named_evidence"):
            self.calibrate(self.bad, "opaque")
        self.assertFalse((self.root/"opaque").exists())

    def test_rejects_ambiguous_or_candidate_controlled_adapter(self):
        self.data["gates"][0]["argv"][0] = "/work/runner"
        self.save()
        with self.assertRaisesRegex(ValueError, "named_evidence_requires_image_executable"):
            external.inspect_profile(self.profile)
        self.data["gates"][0]["argv"][0] = "/usr/local/bin/python3"
        self.data["docker_verifier"]["go_tests"] = {"behavior": {"package": "example.org/x", "test": "TestAnswer"}}
        self.save()
        with self.assertRaisesRegex(ValueError, "invalid adapter test evidence target"):
            external.inspect_profile(self.profile)

    def test_real_docker_adapter(self):
        image = os.environ.get("COMMITVERDICT_DOCKER_VERIFIER_IMAGE")
        if not image:
            if os.environ.get("COMMITVERDICT_REQUIRE_DOCKER") == "1":
                self.fail("required Docker image missing")
            self.skipTest("requires pinned Python image")
        self.data["docker_verifier"].update(image_id=image,
            context=os.environ.get("COMMITVERDICT_DOCKER_VERIFIER_CONTEXT", "default"))
        self.save()
        self.run_controls()
