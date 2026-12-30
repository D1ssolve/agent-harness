"""Scope-constrained import and managed Docker (no provider or host execution)."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from commitverdict.controller import docker_workspace as work, loop
from commitverdict.omo import docker_runner as dr
import test_loop as fixtures
DOCKER_CONFIG = fixtures.DOCKER_CONFIG
from test_docker_go_evidence import events, TARGET


class WorkspaceImportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.source = self.root / "source"
        self.source.mkdir()
        (self.source / "one").write_text("old")
        (self.source / "keep").write_text("keep")
        (self.source / ".git").write_text("gitdir: private")
        (self.source / "existing-link").symlink_to("/no-such")
        self.sandbox = self.root / "work"
        work.copy_checkout(self.source, self.sandbox)

    def test_modified_added_deleted_and_executable(self):
        self.assertFalse((self.sandbox / ".git").exists())
        (self.sandbox / "one").unlink()
        (self.sandbox / "new").write_text("new")
        (self.sandbox / "new").chmod(0o755)
        work.import_changes(self.source, self.sandbox, ("one", "new"))
        self.assertFalse((self.source / "one").exists())
        self.assertEqual((self.source / "new").read_text(), "new")
        self.assertTrue((self.source / "new").stat().st_mode & 0o111)
        self.assertEqual((self.source / ".git").read_text(), "gitdir: private")
        self.assertTrue((self.source / "existing-link").is_symlink())

    def test_rejects_unauthorised_diff_before_import(self):
        (self.sandbox / "one").write_text("edited")
        (self.sandbox / "keep").write_text("tampered")
        with self.assertRaisesRegex(work.WorkspaceError, "scope_violation"):
            work.import_changes(self.source, self.sandbox, ("one",))
        self.assertEqual((self.source / "one").read_text(), "old")

    def test_import_refuses_expired_or_cancelled_work(self):
        (self.sandbox / "one").write_text("edited")
        with self.assertRaisesRegex(work.WorkspaceError, "timeout"):
            work.import_changes(self.source, self.sandbox, ("one",), deadline=0)
        with self.assertRaisesRegex(work.WorkspaceError, "cancelled"):
            work.import_changes(self.source, self.sandbox, ("one",), cancelled=lambda: True)
        self.assertEqual((self.source / "one").read_text(), "old")

    def test_rejects_symlink_and_git_metadata(self):
        (self.sandbox / "one").unlink()
        (self.sandbox / "one").symlink_to("/etc/passwd")
        with self.assertRaisesRegex(work.WorkspaceError, "unsupported_file_type"):
            work.import_changes(self.source, self.sandbox, ("one",))
        (self.sandbox / "one").unlink()
        (self.sandbox / "one").write_text("edited")
        (self.sandbox / ".git").mkdir()
        with self.assertRaisesRegex(work.WorkspaceError, "unsupported_file_type"):
            work.import_changes(self.source, self.sandbox, ("one",))
        self.assertEqual((self.source / "one").read_text(), "old")


class ManagedDockerTests(unittest.TestCase):
    setUp = fixtures.LoopTests.setUp
    git = fixtures.LoopTests.git
    run_job = fixtures.LoopTests.run_job

    def test_counterexample_retry_and_independent_review(self):
        self.policy = replace(self.policy, isolation="docker",
            docker_verifier={**DOCKER_CONFIG, "go_tests": {"acceptance": TARGET}},
            routes=(loop.Route("worker", ("/worker",)),),
            gates=(loop.Gate("acceptance", ("/usr/local/go/bin/go", "test", "-json",
                   "-count=1", "-run", "^TestInvariant$", ".")),),
            reviewer=loop.Gate("review", ("/review",)),
            verification={"spec":{"goal":"Value is correct","criteria":["Value is 42"]},
                          "invariants":[{"id":"INV-1","check":"acceptance","criterion":1}]})
        roles = []
        def simulated(root, *, lock_fd, markers, argv, timeout, readonly_work, step_env, **settings):
            role = step_env["COMMITVERDICT_ROLE"]
            roles.append(role)
            self.assertEqual(readonly_work, role != "executor")
            self.assertFalse((root / "work/.git").exists())
            self.assertEqual(step_env["HOME"], "/step/home")
            self.assertNotIn("SECRET_TOKEN", step_env)
            if role == "executor":
                attempt = int(step_env["COMMITVERDICT_ATTEMPT"])
                if attempt == 2:
                    feedback = json.loads(step_env["COMMITVERDICT_CHECK_FEEDBACK"])
                    self.assertEqual(feedback["result"], "docker_test_failed")
                    self.assertEqual(json.loads(step_env["COMMITVERDICT_COUNTEREXAMPLES"])[0]["id"], "INV-1")
                (root / "work/value").write_text("41" if attempt == 1 else "42")
                (root / "step/metrics.json").write_text('{"tokens":{"total":3}}')
                return dr.ContainerResult(0, "")
            if role == "gate":
                good = (root / "work/value").read_text() == "42"
                return dr.ContainerResult(0 if good else 1, events("pass" if good else "fail"))
            self.assertEqual(json.loads((root / "step/gate-results.json").read_text())[0]["result"], "pass")
            return dr.ContainerResult(0, "")
        with mock.patch.object(dr, "check_available"), mock.patch.object(dr, "supervised", side_effect=simulated):
            state = self.run_job()
        self.assertEqual(state["status"], "accepted", state["reason"])
        self.assertEqual(roles, ["executor", "gate", "executor", "gate", "review"])
        self.assertEqual(state["verification_receipt"]["accepted_sha"], state["commit"])
        self.assertEqual((self.repo / "value").read_text(), "0")
        self.assertEqual((Path(state["worktree"]) / "value").read_text(), "42")

    def test_failed_supervisor_does_not_run_on_host(self):
        with mock.patch.object(dr, "check_available"), mock.patch.object(
                dr, "supervised", side_effect=dr.RunnerError("docker_supervisor_failed")):
            state = self.run_job(isolation="docker", docker_verifier=DOCKER_CONFIG, max_attempts=1)
        self.assertEqual(state["reason"], "attempt_budget/launch_error")
        self.assertIsNone(state["commit"])
        self.assertEqual((self.repo / "value").read_text(), "0")
