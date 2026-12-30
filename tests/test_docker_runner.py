import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from commitverdict.omo import docker_runner as dr

IMAGE = "sha256:" + "a" * 64
CANDIDATE = "b" * 64
ENDPOINT = "unix:///tmp/docker-synthetic.sock"


class DockerRunnerTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name).resolve()
        for name in ("runtime", "state", "work"):
            (self.path / name).mkdir()

    def test_network_is_disabled_and_mounts_are_narrow(self):
        args = dr._plan(self.path, IMAGE, ("node", "/stage/probe.mjs"))
        self.assertIn("--network=none", args)
        self.assertIn("--read-only", args)
        self.assertIn("--pull=never", args)
        self.assertIn("--cap-drop=ALL", args)
        self.assertIn("--user=1000:1000", args)
        self.assertNotIn("--privileged", args)
        mounts = [args[i + 1] for i, x in enumerate(args) if x == "--mount"]
        self.assertEqual(mounts, [f"type=bind,src={self.path}/runtime,dst=/stage,readonly",
                                  f"type=bind,src={self.path}/state,dst=/state",
                                  f"type=bind,src={self.path}/work,dst=/work"])

    def test_verifier_mounts_work_readonly(self):
        args = dr._plan(self.path, IMAGE, ("/bin/sh", "-ec", "true"), readonly_work=True)
        self.assertEqual([args[i + 1] for i, arg in enumerate(args) if arg == "--mount"],
                         [f"type=bind,src={self.path}/work,dst=/work,readonly"])

    def test_verifier_requires_the_local_linux_image(self):
        with patch.object(dr.shutil, "which", return_value="/usr/bin/docker"), \
                patch.object(dr, "_endpoint", return_value=ENDPOINT), \
                patch.object(dr, "_command", side_effect=["linux " + IMAGE, "windows " + IMAGE]) as command:
            dr.check_available("local", IMAGE)
            with self.assertRaisesRegex(dr.RunnerError, "docker_linux_image_required"):
                dr.check_available("local", IMAGE)
        self.assertTrue(all("inspect" in call.args[0] and "pull" not in call.args[0]
                            for call in command.call_args_list))

    def test_rejects_remote_daemon_and_path_escape(self):
        with patch.object(dr, "_command", return_value="tcp://localhost:2375"):
            with self.assertRaisesRegex(dr.RunnerError, "local_docker_required"):
                dr._endpoint("docker", "local", {})
        work = self.path / "work"
        work.rmdir()
        work.symlink_to("/tmp")
        with self.assertRaisesRegex(dr.RunnerError, "invalid_session_directory"):
            dr._plan(self.path, IMAGE, ("node",))

    def test_cleanup_uses_exact_container_and_keeps_session_files(self):
        (self.path / "work" / "saved").write_text("edited")
        with patch.object(dr.shutil, "which", return_value="/usr/bin/docker"), \
                patch.object(dr, "_endpoint", return_value=ENDPOINT), \
                patch.object(dr, "_attach", return_value="response") as attach, \
                patch.object(dr, "_command", side_effect=[CANDIDATE, "removed"]) as call:
            self.assertEqual(dr.execute(self.path, context="local", image_id=IMAGE, argv=("node",)), "response")
        commands = [c.args[0] for c in call.call_args_list]
        self.assertEqual(attach.call_args.args[0][-3:], ["start", "--attach", CANDIDATE])
        self.assertEqual(commands[1][-4:], ["rm", "--force", "--volumes", CANDIDATE])
        self.assertEqual((self.path / "work" / "saved").read_text(), "edited")
        self.assertFalse(list(self.path.glob(".docker-config-*")))

    def test_timeout_cleans_up_and_never_launches_host(self):
        with patch.object(dr.shutil, "which", return_value="/usr/bin/docker"), \
                patch.object(dr, "_endpoint", return_value=ENDPOINT), \
                patch.object(dr, "_attach", side_effect=dr.RunnerError("docker_session_timeout")), \
                patch.object(dr, "_command", side_effect=[CANDIDATE, "removed"]) as call:
            with self.assertRaisesRegex(dr.RunnerError, "^docker_session_timeout$"):
                dr.execute(self.path, context="local", image_id=IMAGE, argv=("node",), timeout=1)
        self.assertEqual(call.call_count, 2)
        self.assertEqual(call.call_args.args[0][-4:], ["rm", "--force", "--volumes", CANDIDATE])

    def test_no_proxy_or_api_settings_inherited_by_docker_cli(self):
        with patch.dict(os.environ, {"DOCKER_HOST": "tcp://bad", "DOCKER_CONFIG": "/bad",
                                      "HTTPS_PROXY": "https://secret", "ANTHROPIC_API_KEY": "secret"}):
            self.assertFalse(set(dr._env()) - {"HOME", "PATH"})

    def test_failure_diagnostic_does_not_copy_private_stderr(self):
        with patch.object(dr.subprocess, "run", return_value=subprocess.CompletedProcess(
                args=["docker"], returncode=1, stdout="", stderr="secret")):
            with self.assertRaisesRegex(dr.RunnerError, "^docker_create_failed$"):
                dr._command(["docker"], {}, "docker_create")

    def test_attach_bounds_and_redacts_process_output(self):
        cmd = [sys.executable, "-c"]
        self.assertEqual(dr._attach(cmd + ["print('result')"], {}, 2), "result")
        for code, reason in ((f"print('x'*{dr.MAX_OUTPUT})", "docker_session_output_limit"),
                             ("raise SystemExit('private')", "docker_session_failed"),
                             ("import time;time.sleep(3)", "docker_session_timeout")):
            with self.subTest(reason=reason), self.assertRaisesRegex(dr.RunnerError, "^" + reason + "$"):
                dr._attach(cmd + [code], {}, 1)
