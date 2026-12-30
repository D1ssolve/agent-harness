"""Named Go test evidence and real, optional native Docker CLI calibration."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from commitverdict import external, verification
from commitverdict.omo import docker_runner as dr, go_test_evidence as ev

PACKAGE = "example.com/control"
TARGET = {"package": PACKAGE, "test": "TestInvariant"}
IMAGE = "sha256:" + "a" * 64


def events(outcome):
    def event(action, **fields):
        return json.dumps({"Action": action, "Package": PACKAGE, **fields})
    return "\n".join([event("start"), event("run", Test="TestInvariant"),
                      event(outcome, Test="TestInvariant"), event(outcome)])


class EvidenceTests(unittest.TestCase):
    def test_distinct_outcomes(self):
        cases = [(0, events("pass"), "pass"), (1, events("fail"), "docker_test_failed"),
                 (1, '{"Action":"build-fail","ImportPath":"example.com/control"}', "docker_build_failed"),
                 (1, '{"Action":"fail","Package":"example.com/control","FailedBuild":"example.com/control"}',
                  "docker_build_failed"),
                 (1, "", "docker_evidence_invalid"), (0, "", "docker_evidence_invalid"),
                 (0, events("skip"), "docker_evidence_invalid"),
                 (1, events("fail").replace("TestInvariant", "TestOther"), "docker_evidence_invalid"),
                 (1, events("fail").replace(PACKAGE, "other"), "docker_evidence_invalid"),
                 (0, events("fail"), "docker_evidence_invalid"),
                 (1, events("pass"), "docker_evidence_invalid"),
                 (1, events("fail") + '\ninvalid', "docker_evidence_invalid"),
                 (1, events("fail") + '\n' + events("fail"), "docker_evidence_invalid")]
        for code, output, verdict in cases:
            with self.subTest(verdict=verdict, output=output):
                self.assertEqual(ev.classify(dr.ContainerResult(code, output), TARGET), verdict)

    def test_state_confirmation(self):
        attach = dr.ContainerResult(1, events("fail"))
        state = {"Status": "exited", "Error": "", "OOMKilled": False, "ExitCode": 1}
        with mock.patch.object(dr, "_command", return_value=json.dumps(state)):
            self.assertIs(dr._confirmed_exit([], "container", {}, attach), attach)
        for override in ({"Status": "created"}, {"Error": "launch refused"}, {"OOMKilled": True},
                         {"ExitCode": 125}, {"ExitCode": 0}):
            with mock.patch.object(dr, "_command", return_value=json.dumps({**state, **override})):
                with self.assertRaisesRegex(dr.RunnerError, "docker_session_unconfirmed"):
                    dr._confirmed_exit([], "container", {}, attach)

    def test_tmpfs_opt_in_preserves_isolation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "work").mkdir()
            old = dr._plan(root, IMAGE, ("/go",), readonly_work=True)
            new = dr._plan(root, IMAGE, ("/go",), readonly_work=True, exec_tmpfs_mib=512)
            self.assertIn("--tmpfs=/tmp:rw,nosuid,nodev,size=32m", old)
            self.assertIn("--tmpfs=/tmp:rw,exec,nosuid,nodev,size=512m,mode=1777", new)
            self.assertIn("GOCACHE=/tmp/go-build", new)
            for flag in ("--network=none", "--read-only", "--pull=never", "--cap-drop=ALL",
                         "--user=1000:1000", "--security-opt=no-new-privileges:true"):
                self.assertIn(flag, new)
            self.assertEqual([new[i+1] for i, v in enumerate(new) if v == "--mount"],
                             [f"type=bind,src={root}/work,dst=/work,readonly"])
            for size in (True, 0, 769, "512"):
                with self.assertRaisesRegex(dr.RunnerError, "invalid_executable_tmpfs"):
                    dr._plan(root, IMAGE, ("/go",), readonly_work=True, exec_tmpfs_mib=size)
            with self.assertRaisesRegex(dr.RunnerError, "invalid_executable_tmpfs"):
                dr._plan(root, IMAGE, ("/go",), exec_tmpfs_mib=512)


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "go.mod").write_text("module " + PACKAGE + "\ngo 1.23\n")
        (self.repo / "answer_test.go").write_text(
            'package control\nimport "testing"\nfunc TestInvariant(t *testing.T) {'
            ' if Answer() != 42 { t.Fatal("expected 42") } }\n')
        self.base = self.commit("package control\nfunc Answer() int { return 1 }\n")
        self.bad = self.commit("package control\nfunc Answer() int { return 2 }\n")
        self.build = self.commit("package control\nfunc Answer() int { return missing }\n")
        self.good = self.commit("package control\nfunc Answer() int { return 42 }\n")
        self.profile = self.root / "profile.json"
        self.data = {"allowed_paths": ["answer.go"],
                     "gates": [{"name": "invariant", "argv": [
                         "/usr/local/go/bin/go", "test", "-json", "-count=1", "-run", "^TestInvariant$", "."]}],
                     "reviewer": {"name": "independent", "argv": ["/bin/sh", "-ec",
                         'test ! -e .git; test ! -e /var/run/docker.sock; ! touch /work/forbidden 2>/dev/null']},
                     "verification": {"spec": {"goal": "Preserve answer", "criteria": ["Return 42"]},
                         "invariants": [{"id": "INV-1", "check": "invariant", "criterion": 1}]},
                     "isolation": "docker", "docker_verifier": {"context": "default", "image_id": IMAGE,
                         "exec_tmpfs_mib": 512, "go_tests": {"invariant": TARGET}},
                     "step_seconds": 90, "total_seconds": 240}
        self.save()

    def save(self):
        self.profile.write_text(json.dumps(self.data))

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Fixture", "-c",
                                        "user.email=fixture@localhost", *args],
                                       cwd=self.repo, text=True).strip()

    def commit(self, source):
        (self.repo / "answer.go").write_text(source)
        self.git("add", ".")
        self.git("commit", "-qm", "control")
        return self.git("rev-parse", "HEAD")

    def verify(self, sha, folder):
        return external.verify(external.Change(base=self.base, candidate=sha), profile=self.profile,
                               repo=self.repo, output=self.root / folder)

    def calibrate(self, bad, folder):
        return external.calibrate(profile=self.profile, repo=self.repo, output=self.root / folder,
                                  base=self.base, bad=bad, good=self.good, expect_failure="invariant")

    def run_mock(self, root, **kwargs):
        if kwargs["argv"][0] == "/bin/sh":
            return dr.ContainerResult(0, "")
        self.assertTrue(kwargs["readonly_work"])
        source = (root / "work" / "answer.go").read_text()
        if "missing" in source:
            return dr.ContainerResult(1, '{"Action":"build-fail","ImportPath":"example.com/control"}')
        if "return 42" in source:
            return dr.ContainerResult(0, events("pass"))
        return dr.ContainerResult(1, events("fail"))

    def assert_not_accepted(self, receipt, verdict):
        self.assertIsNone(receipt.get("accepted_sha"))
        self.assertEqual(receipt["attempts"][0]["checks"][0]["result"], verdict)

    def test_controller_calibrates_named_failure_only(self):
        with mock.patch.object(dr, "check_available"), mock.patch.object(dr, "supervised", side_effect=self.run_mock):
            good = self.verify(self.good, "good")
            self.assertEqual(good["accepted_sha"], self.good)
            self.assertEqual(external.audit(external.Change(base=self.base, candidate=self.good), profile=self.profile,
                receipt=self.root / "good/receipt.json")["decision"], "consistent")
            bad = self.verify(self.bad, "bad")
            self.assert_not_accepted(bad, "docker_test_failed")
            self.assertEqual(bad["counterexamples"][0]["result"], "docker_test_failed")
            build = self.verify(self.build, "build")
            self.assert_not_accepted(build, "docker_build_failed")
            self.assertEqual(build["counterexamples"], [])
            self.assertTrue(self.calibrate(self.bad, "calibration")["passed"])
            self.assertFalse(self.calibrate(self.build, "build-calibration")["passed"])
        with mock.patch.object(dr, "check_available"), mock.patch.object(
                dr, "supervised", side_effect=dr.RunnerError("docker_session_unconfirmed")):
            unavailable = self.verify(self.bad, "unavailable")
            self.assert_not_accepted(unavailable, "launch_error")
            self.assertEqual(unavailable["counterexamples"], [])
            self.assertFalse(self.calibrate(self.bad, "infrastructure-calibration")["passed"])

    def test_profile_binds_option_and_test_target(self):
        baseline = external.inspect_profile(self.profile)
        self.data["docker_verifier"]["exec_tmpfs_mib"] = 256
        self.save()
        self.assertNotEqual(verification.approval(baseline), verification.approval(external.inspect_profile(self.profile)))
        self.data["gates"][0]["argv"].remove("-count=1")
        self.save()
        with self.assertRaisesRegex(ValueError, "uncached named"):
            external.inspect_profile(self.profile)

    @unittest.skipUnless(os.environ.get("COMMITVERDICT_DOCKER_GO_IMAGE"), "requires pinned native Go image")
    def test_real_native_go_calibration(self):
        self.data["docker_verifier"].update(image_id=os.environ["COMMITVERDICT_DOCKER_GO_IMAGE"],
            context=os.environ.get("COMMITVERDICT_DOCKER_VERIFIER_CONTEXT", "default"))
        self.save()
        controls = self.calibrate(self.bad, "live")
        self.assertTrue(controls["passed"], controls)
        receipt = external.read_json(self.root / "live/positive/receipt.json")
        self.assertEqual(receipt["accepted_sha"], self.good)
        self.assertEqual(external.audit(external.Change(base=self.base, candidate=self.good), profile=self.profile,
            receipt=self.root / "live/positive/receipt.json")["decision"], "consistent")
        build = self.verify(self.build, "build-live")
        self.assert_not_accepted(build, "docker_build_failed")
        self.assertEqual(build["counterexamples"], [])
        self.data["docker_verifier"]["go_tests"]["invariant"] = {"package": PACKAGE, "test": "TestAbsent"}
        self.data["gates"][0]["argv"][-2] = "^TestAbsent$"
        self.save()
        absent = self.verify(self.good, "absent-live")
        self.assert_not_accepted(absent, "docker_evidence_invalid")
        self.assertEqual(absent["counterexamples"], [])
        self.data["docker_verifier"]["go_tests"]["invariant"] = TARGET
        self.data["gates"][0]["argv"][-2] = "^TestInvariant$"
        self.data["gates"][0]["argv"][0] = "/does-not-exist/go"
        self.save()
        launch = self.verify(self.bad, "launch-live")
        self.assert_not_accepted(launch, "launch_error")
        self.assertEqual(launch["counterexamples"], [])
