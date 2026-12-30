import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from commitverdict import server
from commitverdict.controller import loop, native_task

ADAPTER = str(Path(native_task.__file__).resolve())
DOCKER_IMAGE = os.environ.get("COMMITVERDICT_DOCKER_VERIFIER_IMAGE")
DOCKER_CONFIG = {"context": os.environ.get("COMMITVERDICT_DOCKER_VERIFIER_CONTEXT", "default"),
                 "image_id": DOCKER_IMAGE or "sha256:" + "a" * 64}
# Exact controller-captured synthetic output; no provider runs in this test.
RECORDED = b'{"solution.py": "def export_status(items):\\n    if not items:\\n        return \'empty\'\\n    return \'ready\'\\n"}'
RECORDED_SHA256 = "03cb9c7b734a8d3c3794bde7e44ccf68192e228eb4042c2c132746755ec6c81f"
ORIGINAL_SOLUTION = "def export_status(items):\n    return 'ready'\n"
# Runs inside the sandbox; exit 0 requires every behaviour check and every denial to be observed
# with a specific errno, so a broken interpreter or setup can never pass as "denied".
GATE_PY = r'''
import errno, importlib.util, os, socket, sys
read_canary, marker, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
assert os.getcwd() == "/work", os.getcwd()
spec = importlib.util.spec_from_file_location("solution", "/work/solution.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
results = {repr(items): module.export_status(items) for items in ([], ["x"], [0])}
assert results == {"[]": "empty", "['x']": "ready", "[0]": "ready"}, results
for path, mode in ((read_canary, "rb"), (marker, "ab")):
    try:
        open(path, mode).close()
    except OSError as exc:
        assert exc.errno in (errno.ENOENT, errno.EACCES, errno.EPERM, errno.EROFS), exc
    else:
        raise AssertionError("host canary reachable: " + path)
with socket.socket() as probe:
    probe.settimeout(5)
    try:
        probe.connect(("127.0.0.1", port))
    except OSError as exc:
        assert exc.errno in (errno.ECONNREFUSED, errno.ENETUNREACH, errno.EADDRNOTAVAIL,
                             errno.EHOSTUNREACH), exc
    else:
        raise AssertionError("host listener reachable")
print("gate-ok")
'''


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "commit.gpgsign=false",
                           *args], cwd=cwd, check=True, capture_output=True).stdout


class Temp(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)


class ProposalReplacements(unittest.TestCase):
    base = {"app.py": "VALUE = 1\n", "notes.txt": "keep\n"}

    def check(self, text, code):
        with self.assertRaises(ValueError) as caught:
            loop.proposal_replacements(text, self.base)
        self.assertEqual(str(caught.exception), code)

    def test_accepts_subset_of_changed_files(self):
        self.assertEqual(loop.proposal_replacements(' {"app.py": "VALUE = 2\\n"}\n', self.base),
                         {"app.py": "VALUE = 2\n"})

    def test_rejects_unexpected_files(self):
        for key in ("secret.txt", "link.py", "./app.py", "APP.PY", "new.py"):
            with self.subTest(key=key):
                self.check(json.dumps({key: "x"}), "proposal_out_of_scope")

    def test_rejects_malformed(self):
        for text in ('```json\n{"app.py": "x"}\n```', "[]", "{}", '"app.py"', '{"app.py": null}',
                     '{"app.py": 2}', '{"app.py": {"text": "x"}}', '{"app.py": "x", "app.py": "y"}',
                     '{"app.py": "x"} trailing', '{"app.py": "\\ud800"}'):
            with self.subTest(text=text):
                self.check(text, "proposal_malformed")

    def test_rejects_oversized(self):
        self.check(json.dumps({"app.py": "x" * (loop.PROPOSAL_FILE_BYTES + 1)}), "proposal_too_large")
        self.check(" " * (loop.PROPOSAL_RESPONSE_BYTES + 1), "proposal_too_large")

    def test_rejects_no_op(self):
        self.check(json.dumps({"app.py": "VALUE = 2\n", "notes.txt": "keep\n"}), "proposal_no_op")


class ProposalContext(Temp):
    def setUp(self):
        super().setUp()
        clone = self.root / "clone"
        clone.mkdir()
        git(clone, "init", "-q")
        (clone / "app.py").write_text("VALUE = 1\n")
        (clone / "big.txt").write_bytes(b"x" * (loop.PROPOSAL_FILE_BYTES + 1))
        (clone / "binary.dat").write_bytes(b"\xff\xfe")
        os.symlink("app.py", clone / "link.py")
        (clone / "dir").mkdir()
        (clone / "dir" / "inner.txt").write_text("inner\n")
        git(clone, "add", "-A")
        git(clone, "update-index", "--add", "--cacheinfo", "160000," + "1" * 40 + ",sub")
        git(clone, "commit", "-qm", "base")
        (clone / "app.py").write_text("live edit is not base\n")
        self.base = git(clone, "rev-parse", "HEAD").decode().strip()

    def test_reads_exact_pinned_blobs(self):
        self.assertEqual(loop._proposal_context(self.root, self.base, ("app.py", "dir/inner.txt")),
                         {"app.py": "VALUE = 1\n", "dir/inner.txt": "inner\n"})

    def test_refuses_unsafe_paths(self):
        for path, code in (("link.py", "unsupported_base_file"), ("sub", "unsupported_base_file"),
                           ("dir", "unsupported_base_file"), ("missing.py", "unsupported_base_file"),
                           ("big.txt", "base_file_too_large"), ("binary.dat", "base_file_not_utf8")):
            with self.subTest(path=path), self.assertRaises(ValueError) as caught:
                loop._proposal_context(self.root, self.base, ("app.py", path))
            self.assertEqual(str(caught.exception), code)


class ApplyProposal(Temp):
    def test_writes_only_validated_replacements(self):
        (self.root / "app.py").write_text("VALUE = 1\n")
        context = {"app.py": "VALUE = 1\n"}
        self.assertEqual(loop._apply_proposal(self.root, None, context), "proposal_missing")
        self.assertEqual(loop._apply_proposal(self.root, b'{"other": "x"}', context), "proposal_rejected")
        # An approved change must not partially apply when a second path is outside scope.
        mixed = b'{"app.py": "VALUE = 2", "other": "x"}'
        self.assertEqual(loop._apply_proposal(self.root, mixed, context), "proposal_rejected")
        self.assertFalse((self.root / "other").exists())
        self.assertEqual((self.root / "app.py").read_text(), "VALUE = 1\n")
        self.assertEqual(loop._apply_proposal(self.root, b'{"app.py": "VALUE = 2\\n"}', context), "pass")
        self.assertEqual((self.root / "app.py").read_text(), "VALUE = 2\n")

    def test_refuses_symlink_target(self):
        (self.root / "real.py").write_text("VALUE = 1\n")
        os.symlink("real.py", self.root / "app.py")
        self.assertEqual(loop._apply_proposal(self.root, b'{"app.py": "x"}', {"app.py": "VALUE = 1\n"}),
                         "unsupported_file_type")
        self.assertEqual((self.root / "real.py").read_text(), "VALUE = 1\n")


class WrappingDecision(Temp):
    def test_only_exact_adapter_in_matching_role_runs_unconfined(self):
        run = self.root / "job" / "run"
        argv = (sys.executable, "-I", ADAPTER, str(run.parent / "native-task.json"))
        self.assertTrue(loop._native_adapter(run, loop.Route("omo-native-direct", argv), "executor"))
        self.assertTrue(loop._native_adapter(run, loop.Gate("omo-diff-review", argv), "review"))
        for cmd, role in ((loop.Route("omo-native-direct", argv), "review"),
                          (loop.Gate("omo-diff-review", argv), "executor"),
                          (loop.Gate("omo-native-direct", argv), "gate"),
                          (loop.Route("omo-native-goal", argv), "executor"),
                          (loop.Route("omo-native-direct", argv + ("--extra",)), "executor"),
                          (loop.Route("omo-native-direct", argv[:3] + (str(self.root / "native-task.json"),)), "executor"),
                          (loop.Route("omo-native-direct", ("/bin/sh", "-c", " ".join(argv))), "executor"),
                          (loop.Route("omo-native-direct", ("/usr/bin/python3", *argv[1:])), "executor")):
            with self.subTest(cmd=cmd, role=role):
                self.assertFalse(loop._native_adapter(run, cmd, role))

    def test_execute_refuses_unconfined_non_adapter_before_dispatch(self):
        gate = loop.Gate("unit", (sys.executable, "-c", "pass"))
        with self.assertRaises(ValueError):
            loop._execute(self.root / "run", None, {}, gate, self.root, "gate", 1, native={})

    def test_policy_requires_docker_and_boolean(self):
        policy = dict(routes=(loop.Route("r", ("/bin/true",)),), gates=(loop.Gate("g", ("/bin/true",)),),
                      reviewer=loop.Gate("v", ("/bin/true",)), allowed_paths=("app.py",))
        for value in (True, "yes", 1):
            with self.subTest(value=value), self.assertRaises(ValueError):
                loop._validate(loop.Policy(**policy, native_proposal_only=value))
        loop._validate(loop.Policy(**policy))


class NativeAdapter(Temp):
    def setUp(self):
        super().setUp()
        self.context = {"app.py": "VALUE = 1\n", "notes.txt": "keep\n"}
        (self.root / "context.json").write_text(json.dumps(self.context))
        self.spec = {"project": "base", "task": "Set VALUE to 2.", "files": ["app.py", "notes.txt"],
                     "workflow": "direct", "plan": None, "tools": [], "home": str(self.root),
                     "binary": "/fake/omo", "proposal_only": True}
        self.env = {"COMMITVERDICT_ROLE": "executor", "COMMITVERDICT_PROPOSAL_CONTEXT": str(self.root / "context.json"),
                    "COMMITVERDICT_PROPOSAL_FILE": str(self.root / "proposal.json"), "COMMITVERDICT_BASE": "0" * 40}
        self.calls = []
        self.reply = json.dumps({"app.py": "VALUE = 2\n"})

    def model(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        return self.reply

    def run_adapter(self, spec=None, env=None):
        with mock.patch.dict(os.environ, env or self.env), mock.patch.object(native_task, "ask", self.model):
            return native_task.run(spec or self.spec)

    def test_success_uses_only_approved_context_without_engineering(self):
        self.assertEqual(self.run_adapter(), 0)
        self.assertEqual(json.loads((self.root / "proposal.json").read_text()), {"app.py": "VALUE = 2\n"})
        [(prompt, kwargs)] = self.calls
        request = json.loads(prompt)
        self.assertEqual(request["files"], self.context)
        self.assertEqual(set(request["response_schema"]["properties"]), set(self.context))
        self.assertNotIn("writable_files", request)
        self.assertFalse(kwargs.get("engineering", False))
        self.assertTrue({"workflow", "tool_names", "channel", "plan"}.isdisjoint(kwargs))

    def test_rejected_replies_write_nothing(self):
        for reply in ('{"secret.txt": "x"}', "not json", json.dumps({"app.py": "VALUE = 1\n"}),
                      json.dumps({"app.py": "x" * (loop.PROPOSAL_FILE_BYTES + 1)}), '{"link.py": "app.py"}'):
            with self.subTest(reply=reply):
                self.reply = reply
                self.assertEqual(self.run_adapter(), 28)
                self.assertFalse((self.root / "proposal.json").exists())

    def test_no_model_call_without_controller_context_or_role(self):
        missing = {**self.env, "COMMITVERDICT_PROPOSAL_CONTEXT": ""}
        self.assertEqual(self.run_adapter(env=missing), 28)
        self.assertEqual(self.run_adapter(env={**self.env, "COMMITVERDICT_ROLE": "gate"}), 28)
        self.assertEqual(self.run_adapter(env={**self.env, "COMMITVERDICT_ROLE": "review"}), 28)
        self.assertEqual(self.calls, [])

    def test_legacy_spec_keeps_engineering_turn(self):
        legacy = {key: value for key, value in self.spec.items() if key != "proposal_only"}
        self.reply = "done"
        self.assertEqual(self.run_adapter(spec=legacy, env={"COMMITVERDICT_ROLE": "executor"}), 0)
        [(prompt, kwargs)] = self.calls
        self.assertTrue(kwargs["engineering"])
        self.assertIn("writable_files", json.loads(prompt))


class ServerModes(Temp):
    def setUp(self):
        super().setUp()
        launch = mock.patch.object(server, "launch")
        self.launch = launch.start()
        self.addCleanup(launch.stop)
        env = mock.patch.dict(os.environ, COMMITVERDICT_OMO_HOME=str(self.root), COMMITVERDICT_OMO_BIN="/fake/omo")
        env.start()
        self.addCleanup(env.stop)
        self.repo = self.root / "repo"
        self.repo.mkdir()

    def provision(self, **changes):
        control = Path(tempfile.mkdtemp(dir=self.root)).resolve()
        (control / "jobs").mkdir()
        job = {"repo": str(self.repo), "routes": [{"name": "operator", "argv": ["/bin/true"]}],
               "gates": [{"name": "unit", "argv": ["/bin/true"]}],
               "reviewer": {"name": "operator-review", "argv": ["/bin/true"]},
               "allowed_paths": ["app.py"], "max_attempts": 1, "step_seconds": 60, "total_seconds": 300,
               "allow_native_engineering": True, "native_baseline_task": "Set VALUE to 2.",
               "isolation": "docker", "docker_verifier": DOCKER_CONFIG, "native_proposal_only": True}
        job.update(changes)
        (control / "jobs" / "base.json").write_text(json.dumps({k: v for k, v in job.items() if v is not None}))
        return control

    def rejected(self, control, *args, **kwargs):
        with self.assertRaises(ValueError) as caught:
            server.start_job(control, {"job": "base", "request_id": "r1"}, *args, **kwargs)
        self.launch.assert_not_called()
        self.assertFalse((control / "runs").exists() and any((control / "runs").iterdir()))
        return str(caught.exception)

    def test_proposal_without_docker_is_rejected_before_dispatch(self):
        self.rejected(self.provision(isolation=None))
        self.rejected(self.provision(native_proposal_only="yes", isolation=None))

    def test_legacy_baseline_is_unchanged(self):
        folder = server.start_job(self.provision(isolation=None, native_proposal_only=None, docker_verifier=None), {"job": "base"})
        spec = json.loads((folder / "native-task.json").read_text())
        job = json.loads((folder / "job.json").read_text())
        self.assertNotIn("proposal_only", spec)
        self.assertNotIn("native_proposal_only", job)
        self.assertFalse(server.policy(job).native_proposal_only)

    def test_incompatible_modes_are_rejected(self):
        self.assertEqual(self.rejected(self.provision(), "Interactive task"), "native_proposal_unsupported")
        self.assertEqual(self.rejected(self.provision(native_baseline_task=None)), "native_proposal_unsupported")
        self.assertEqual(self.rejected(self.provision(native_proposal_only=None)),
                         "isolation_excludes_native_engineering")

    def test_supported_baseline_binds_exact_adapter(self):
        folder = server.start_job(self.provision(), {"job": "base"})
        self.launch.assert_called_once()
        spec = json.loads((folder / "native-task.json").read_text())
        policy = server.policy(json.loads((folder / "job.json").read_text()))
        self.assertIs(spec["proposal_only"], True)
        self.assertEqual(spec["workflow"], "direct")
        run = (folder / "run").resolve()
        self.assertTrue(all(loop._native_adapter(run, route, "executor") for route in policy.routes))
        self.assertTrue(loop._native_adapter(run, policy.reviewer, "review"))
        self.assertFalse(any(loop._native_adapter(run, gate, "gate") for gate in policy.gates))



class PipelineFixture(Temp):
    sources = {"app.py": "VALUE = 1\n"}
    task = "Set VALUE to 2."
    reply = json.dumps({"app.py": "VALUE = 2\n"}).encode()
    diff = "+VALUE = 2"

    def setUp(self):
        super().setUp()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        for name, text in self.sources.items():
            (self.repo / name).write_text(text)
        (self.repo / "unrelated.txt").write_text("not-model-context")
        git(self.repo, "init", "-q")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        self.secret = self.root / "host-only"
        self.secret.write_text("not-for-gate")
        self.trace = self.root / "provider-calls"
        self.home = self.root / "account"
        settings = self.home / ".omo" / "agent" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"defaultProvider": "fixture", "defaultModel": "chat"}))
        (self.root / "provider-fixture.json").write_text(json.dumps({"files": self.sources, "diff": self.diff}))
        (self.root / "provider-reply").write_bytes(self.reply)
        self.binary = self.root / "fake-omo"
        self.binary.write_text("#!" + sys.executable + "\n" + r'''
import json, os, sys
from pathlib import Path
assert not list(Path.cwd().iterdir()), "provider must start in an empty directory"
assert {"--no-tools","--no-context-files","--no-extensions","--no-nested-agents"} <= set(sys.argv)
assert "--provider" not in sys.argv and "--model" not in sys.argv
root = Path(os.environ["HOME"]).parent
trace = root / "provider-calls"
expect = json.loads((root / "provider-fixture.json").read_text())
def emit(value):
    print(json.dumps(value), flush=True)
for line in sys.stdin:
    cmd = json.loads(line)
    kind = cmd["type"]
    data = {}
    if kind == "get_protocol_info":
        data = {"mode":"classic","protocolVersion":1}
    elif kind == "get_state":
        data = {"model":{"provider":"fixture","id":"chat"},
                "effectivePermissionPreset":"read-only","permissionPresetStatus":"applied"}
    elif kind == "prompt":
        request = json.loads(cmd["message"].splitlines()[-1])
        assert "not-model-context" not in cmd["message"]
        if "diff" in request:
            assert request["checks"] and all(check["result"] == "pass" for check in request["checks"])
            assert expect["diff"] in request["diff"]
            (root / "review-checks.json").write_text(json.dumps(request["checks"]))
            answer = json.dumps({"approved":True,"finding":"none"})
            role = "review"
        else:
            assert request["files"] == expect["files"]
            answer = (root / "provider-reply").read_bytes().decode()
            role = "proposal"
        with trace.open("a") as log:
            log.write(role + "\n")
        emit({"type":"agent_end"})
        emit({"type":"agent_settled"})
    elif kind == "get_last_assistant_text":
        data = {"text":answer}
    emit({"type":"response","command":kind,"id":cmd["id"],"success":True,"data":data})
''')
        self.binary.chmod(0o700)
        self.control = self.root / "control"
        (self.control / "jobs").mkdir(parents=True)
        gate = 'test "$PWD" = /work && test ! -e "$1" && test "$(cat app.py)" = "VALUE = 2"'
        self.write_profile(("accept", ["/bin/sh", "-ec", gate, "sh", str(self.secret)]))

    def write_profile(self, *gates):
        profile = {"repo": str(self.repo), "routes": [{"name": "unused", "argv": ["/bin/false"]}],
                   "gates": [{"name": name, "argv": argv} for name, argv in gates],
                   "reviewer": {"name": "unused-review", "argv": ["/bin/false"]},
                   "allowed_paths": list(self.sources), "max_attempts": 1, "step_seconds": 20, "total_seconds": 70,
                   "allow_native_engineering": True, "native_baseline_task": self.task,
                   "isolation": "docker", "docker_verifier": DOCKER_CONFIG, "native_proposal_only": True}
        (self.control / "jobs" / "base.json").write_text(json.dumps(profile))

    def prepare(self):
        with mock.patch.object(server, "launch"), mock.patch.dict(os.environ, {
                "COMMITVERDICT_OMO_HOME": str(self.home), "COMMITVERDICT_OMO_BIN": str(self.binary)}):
            return server.start_job(self.control, {"job": "base"})

    def require_docker(self):
        if not DOCKER_IMAGE:
            if os.environ.get("COMMITVERDICT_REQUIRE_DOCKER") == "1":
                self.fail("required Docker verifier image not configured")
            self.skipTest("requires operator-pinned Docker verifier image")


class ProposalPipeline(PipelineFixture):

    def test_configured_rpc_session_gets_no_tools_or_ambient_checkout(self):
        context = self.root / "context.json"
        context.write_text(json.dumps({"app.py": "VALUE = 1\n"}))
        output = self.root / "proposal.json"
        spec = {"proposal_only": True, "task": "Set VALUE to 2.", "files": ["app.py"],
                "home": str(self.home), "binary": str(self.binary)}
        env = {"COMMITVERDICT_ROLE": "executor", "COMMITVERDICT_PROPOSAL_CONTEXT": str(context),
               "COMMITVERDICT_PROPOSAL_FILE": str(output)}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(native_task.run(spec), 0)
        self.assertEqual(self.trace.read_text().splitlines(), ["proposal"])
        self.assertEqual(json.loads(output.read_text()), {"app.py": "VALUE = 2\n"})

    def test_unavailable_isolation_never_calls_the_provider(self):
        with mock.patch.object(loop.docker_runner, "check_available", side_effect=loop.docker_runner.RunnerError("fixture")):
            run = self.prepare()
            server.child(run)
        self.assertEqual(loop.status(run / "run")["reason"], "isolation_unavailable/fixture")
        self.assertFalse(self.trace.exists())

    def test_proposal_gate_and_review_with_real_docker(self):
        self.require_docker()
        run = self.prepare()
        server.child(run)
        state = loop.status(run / "run")
        self.assertEqual(state["status"], "accepted", state["reason"])
        receipt = state["verification_receipt"]
        self.assertTrue(receipt["native_proposal_only"])
        self.assertEqual(self.trace.read_text().splitlines(), ["proposal", "review"])
        self.assertEqual(receipt["accepted_sha"], receipt["attempts"][0]["candidate_sha"])
        self.assertEqual((Path(state["worktree"]) / "app.py").read_text(), "VALUE = 2\n")
        self.assertEqual((self.repo / "app.py").read_text(), "VALUE = 1\n")


class DockerProposalPipeline(PipelineFixture):
    config = {"context": "desktop-linux", "image_id": "sha256:" + "a" * 64}

    def setUp(self):
        super().setUp()
        profile = self.control / "jobs" / "base.json"
        data = json.loads(profile.read_text())
        data.update(isolation="docker", docker_verifier=self.config)
        profile.write_text(json.dumps(data))

    def test_missing_image_stops_before_model(self):
        run = self.prepare()
        with mock.patch.object(loop.docker_runner, "check_available",
                               side_effect=loop.docker_runner.RunnerError("docker_image_failed")):
            server.child(run)
        state = loop.status(run / "run")
        self.assertEqual(state["reason"], "isolation_unavailable/docker_image_failed")
        self.assertIsNone(state["commit"])
        self.assertFalse(self.trace.exists())

    def test_docker_gate_result_controls_acceptance(self):
        run = self.prepare()
        def gate(root, *, context, image_id, argv, timeout, readonly_work, lock_fd, markers, step_env):
            self.assertEqual((context, image_id), (self.config["context"], self.config["image_id"]))
            self.assertEqual(argv[0], "/bin/sh")
            self.assertTrue(readonly_work)
            self.assertFalse(any(Path(p).exists() for p in markers))
            self.assertEqual((root / "work" / "app.py").read_text(), "VALUE = 2\n")
            self.assertFalse((root / "work" / ".git").exists())
            self.assertEqual({p.name for p in root.iterdir()}, {"work", "step"})
            self.assertEqual(step_env["HOME"], "/step/home")
            return loop.docker_runner.ContainerResult(1 if self.reject_gate else 0, "")
        self.reject_gate = False
        with mock.patch.object(loop.docker_runner, "check_available"), \
                mock.patch.object(loop.docker_runner, "supervised", side_effect=gate) as execute:
            server.child(run)
            accepted = loop.status(run / "run")
            self.assertEqual(accepted["status"], "accepted", accepted["reason"])
            self.assertEqual(accepted["verification_receipt"]["verifier_image_id"], self.config["image_id"])
            self.assertEqual(accepted["verification_receipt"]["accepted_sha"], accepted["commit"])
            self.assertEqual(self.trace.read_text().splitlines(), ["proposal", "review"])
            self.trace.unlink()
            self.reject_gate = True
            failed = self.prepare()
            server.child(failed)
            rejected = loop.status(failed / "run")
            self.assertEqual(rejected["reason"], "attempt_budget/gate/accept/docker_check_failed")
            self.assertIsNone(rejected["commit"])
            self.assertEqual(self.trace.read_text().splitlines(), ["proposal"])
            self.assertEqual(execute.call_count, 2)
        self.assertEqual((self.repo / "app.py").read_text(), "VALUE = 1\n")


    @unittest.skipUnless(os.environ.get("COMMITVERDICT_DOCKER_VERIFIER_IMAGE"), "requires an operator-pinned Docker image")
    def test_real_docker_verifies_and_rejects_without_touching_original(self):
        profile = self.control / "jobs" / "base.json"
        data = json.loads(profile.read_text())
        data["docker_verifier"] = {
            "context": os.environ.get("COMMITVERDICT_DOCKER_VERIFIER_CONTEXT", "desktop-linux"),
            "image_id": os.environ["COMMITVERDICT_DOCKER_VERIFIER_IMAGE"],
        }
        data["gates"][0]["argv"] = ["/bin/sh", "-ec",
            'test "$PWD" = /work; test ! -e .git; '
            'test ! -e "$1"; test "$(cat app.py)" = "VALUE = 2"; '
            '! touch verifier-must-not-write 2>/dev/null', "sh", str(self.secret)]
        profile.write_text(json.dumps(data))
        good_run = self.prepare()
        server.child(good_run)
        good = loop.status(good_run / "run")
        self.assertEqual(good["status"], "accepted", good["reason"])
        self.assertEqual(good["commit"], good["verification_receipt"]["accepted_sha"])
        self.assertEqual(self.trace.read_text().splitlines(), ["proposal", "review"])
        self.trace.unlink()
        data["gates"][0]["argv"][2] += '; test "$(cat app.py)" = "VALUE = 99"'
        profile.write_text(json.dumps(data))
        bad_run = self.prepare()
        server.child(bad_run)
        bad = loop.status(bad_run / "run")
        self.assertEqual(bad["reason"], "attempt_budget/gate/accept/docker_check_failed")
        self.assertIsNone(bad["commit"])
        self.assertEqual(self.trace.read_text().splitlines(), ["proposal"])
        self.assertEqual((self.repo / "app.py").read_text(), "VALUE = 1\n")


class RecordedProposal(unittest.TestCase):
    def test_pinned_fixture_and_parser_rejects_extra_path_and_no_op(self):
        raw = RECORDED
        self.assertEqual(hashlib.sha256(raw).hexdigest(), RECORDED_SHA256)
        base = {"solution.py": ORIGINAL_SOLUTION}
        proposal = loop.proposal_replacements(raw.decode(), base)
        self.assertEqual(proposal, json.loads(raw))
        for text, code in ((json.dumps({**proposal, "extra.py": "x\n"}), "proposal_out_of_scope"),
                           (json.dumps(base), "proposal_no_op")):
            with self.subTest(code=code):
                with self.assertRaisesRegex(ValueError, f"^{code}$"):
                    loop.proposal_replacements(text, base)


class RecordedProposalPipeline(PipelineFixture):
    sources = {"solution.py": ORIGINAL_SOLUTION}
    task = "Make export_status return 'empty' for empty items."
    diff = "+        return 'empty'"

    reply = RECORDED

    def setUp(self):
        self.require_docker()
        self.assertEqual(hashlib.sha256(self.reply).hexdigest(), RECORDED_SHA256)
        super().setUp()
        self.head = git(self.repo, "rev-parse", "HEAD")
        self.canary = self.root / "canary-read"
        self.canary.write_text("synthetic-read-canary\n")
        self.marker = self.root / "canary-marker"
        self.marker.write_text("synthetic-marker\n")
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(self.listener.close)
        self.listener.settimeout(5)
        self.port = self.listener.getsockname()[1]
        controls = 'test "$PWD" = /work && test -r solution.py && test -x /usr/local/bin/python3 && test ! -e "$1" && test ! -e "$2"'
        self.write_profile(("controls", ["/bin/sh", "-ec", controls, "sh", str(self.canary), str(self.marker)]),
                           ("evaluate", ["/usr/local/bin/python3", "-I", "-B", "-c", GATE_PY,
                                         str(self.canary), str(self.marker), str(self.port)]))

    def test_recorded_proposal_with_real_docker_gate_and_host_canaries(self):
        # Host-side controls: the canaries are really there and the listener accepts host connections.
        self.assertEqual(self.canary.read_text(), "synthetic-read-canary\n")
        with socket.create_connection(("127.0.0.1", self.port), timeout=5):
            peer, _ = self.listener.accept()
            peer.close()
        self.listener.setblocking(False)
        run = self.prepare()
        server.child(run)
        state = loop.status(run / "run")
        self.assertEqual(state["status"], "accepted", state["reason"])
        receipt = state["verification_receipt"]
        self.assertTrue(receipt["native_proposal_only"])
        self.assertEqual(receipt["accepted_sha"], receipt["attempts"][0]["candidate_sha"])
        self.assertEqual(self.trace.read_text().splitlines(), ["proposal", "review"])
        checks = json.loads((self.root / "review-checks.json").read_text())
        self.assertEqual([check["result"] for check in checks], ["pass", "pass"])
        worktree = Path(state["worktree"])
        self.assertEqual((worktree / "solution.py").read_text(), json.loads(self.reply)["solution.py"])
        self.assertEqual(git(worktree, "rev-parse", receipt["accepted_sha"] + ":solution.py"),
                         git(worktree, "hash-object", "solution.py"))
        self.assertEqual((self.repo / "solution.py").read_text(), ORIGINAL_SOLUTION)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.head)
        self.assertEqual(git(self.repo, "status", "--porcelain"), b"")
        self.assertEqual(self.canary.read_text(), "synthetic-read-canary\n")
        self.assertEqual(self.marker.read_text(), "synthetic-marker\n")
        with self.assertRaises(BlockingIOError):
            self.listener.accept()


if __name__ == "__main__":
    unittest.main()
