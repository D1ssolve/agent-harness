import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from commitverdict import server, setup_hermes
from commitverdict.controller import live_worktree, worktree_state
from commitverdict.controller.live_worktree import GATE_PATH
from test_omo_chat import FAKE
from commitverdict.workspace import authorize, binding, select_workspace, session_binding


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.main = self.root / "main"
        self.main.mkdir()
        self.git(self.main, "init", "-q")
        (self.main / "input").write_text("original")
        self.git(self.main, "add", "input")
        self.git(self.main, "commit", "-qm", "base")
        self.task = self.root / ".tasks/TASK-1"
        self.task.mkdir(parents=True)
        self.tree = self.task / "service A"
        self.git(self.main, "worktree", "add", "-qb", "task-1", str(self.tree))
        self.control = self.root / "control"
        self.home = self.root / "account"
        agent = self.home / ".omo/agent"
        agent.mkdir(parents=True)
        (agent/"settings.json").write_text(json.dumps({"defaultProvider":"fixture","defaultModel":"chat"}))
        self.binary = self.root / "fake-omo"
        self.binary.write_text("#!" + sys.executable + "\n" + FAKE)
        self.binary.chmod(0o700)
        (self.home/"case").write_text("change")
        env = patch.dict(os.environ, COMMITVERDICT_OMO_HOME=str(self.home), COMMITVERDICT_OMO_BIN=str(self.binary))
        self.selected = binding(self.tree)
        env.start()
        self.addCleanup(env.stop)

    def call(self, name, args):
        return server.call(self.control, name, args, selected=self.selected)

    def git(self, cwd, *args):
        return subprocess.check_output(["git","-c","core.hooksPath=/dev/null","-c","user.name=Fixture",
                                        "-c","user.email=fixture@localhost",*args],cwd=cwd)

    def test_launcher_binds_linked_worktree_and_resume(self):
        selected = binding(self.tree)
        (self.tree / "pkg").mkdir()
        self.assertEqual(select_workspace(self.tree / "pkg"), selected)
        self.assertEqual(select_workspace(self.main), binding(self.main))
        with patch("os.chdir") as chdir:
            args = setup_hermes.chat_workspace(["--in",str(self.tree), "--allow-omo-context", "--continue"],self.control)
        self.assertEqual(args[-2:], ["--in",str(self.tree)])
        chdir.assert_called_once_with(str(self.tree))
        self.assertEqual(session_binding(self.control, self.tree), selected)

    def test_optional_workflows_are_bound_to_the_selected_worktree_and_branch(self):
        from commitverdict.omo import workflows
        from commitverdict.workspace import scope_dir
        names = ",".join(workflows.BOUND_OPTIONAL)
        def allowed():
            project = server.read_job(scope_dir(self.control, self.tree), "current", binding(self.tree))
            return project["native_workflow_tools"]
        self.assertFalse(allowed())
        with patch("os.chdir"):
            args = setup_hermes.chat_workspace(["--in",str(self.tree),"--allow-omo-context",
                                               "--omo-workflows=" + names], self.control)
        self.assertNotIn("--omo-workflows=" + names, args)
        self.assertEqual(allowed(), {k:sorted(workflows.EXTRA[k]) for k in workflows.BOUND_OPTIONAL})
        self.git(self.tree, "switch", "-qc", "unrelated")
        self.assertFalse(allowed())
        self.git(self.tree, "switch", "-q", "task-1")
        with patch("os.chdir"):
            setup_hermes.chat_workspace(["--in",str(self.tree),"--omo-workflows=none"], self.control)
        self.assertFalse(allowed())

    def run_job(self, key):
        first = self.call("omo_engineer", {"task":"Update input", "request_id":key})
        until = time.monotonic() + 60
        while time.monotonic() < until:
            result = self.call("omo_wait", {"run_id":first["run_id"],"timeout_seconds":3})
            if result["status"] not in {"queued","running"}:
                return result
        self.fail("run timeout")

    def test_existing_checkout_index_and_dirty_files_survive(self):
        (self.tree / "staged").write_text("staged\n")
        self.git(self.tree, "add", "staged")
        (self.tree / "staged").write_text("also unstaged\n")
        (self.tree / "notes").write_text("not tracked")
        before = self.git(self.tree,"diff","--cached")
        count = self.git(self.tree, "worktree", "list", "--porcelain")
        result = self.run_job("one")
        self.assertEqual(result["status"],"checked",result)
        self.assertRegex(result["checked_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(result["checked_sha256"], result["verification_input_sha256"])
        self.assertEqual(result["worktree"],str(self.tree))
        self.assertEqual(result["checks"],{"unstaged-whitespace":"pass","staged-whitespace":"pass"})
        self.assertEqual((self.tree/"input").read_text(),"new")
        self.assertEqual((self.main/"input").read_text(),"original")
        self.assertEqual((self.tree/"staged").read_text(),"also unstaged\n")
        self.assertEqual((self.tree/"notes").read_text(),"not tracked")
        self.assertEqual(self.git(self.tree,"diff","--cached"),before)
        self.assertEqual(self.git(self.tree,"worktree","list","--porcelain"),count)
        self.assertEqual(self.run_job("one")["run_id"],result["run_id"])
        self.assertFalse(any(self.control.rglob("clone")))

    def test_fingerprint_tracks_index_and_visible_files_without_following_links(self):
        check = self.root / "fingerprint"
        check.mkdir()
        (self.tree / ".gitignore").write_text("ignored\n")
        outside = self.root / "outside"
        outside.write_text("first")
        (self.tree / "link").symlink_to(outside)

        def snapshot():
            return worktree_state.fingerprint(check, self.tree, time.time() + 10)

        original = snapshot()
        outside.write_text("second")
        (self.tree / "ignored").write_text("build output")
        self.assertEqual(snapshot(), original)
        (self.tree / "visible").write_text("untracked")
        untracked = snapshot()
        self.assertNotEqual(untracked, original)
        self.git(self.tree, "add", "visible")
        self.assertNotEqual(snapshot(), untracked)  # Same file bytes, changed index.
        (self.tree / "input").unlink()
        missing = snapshot()
        (self.tree / "input").write_text("new bytes")
        self.assertNotEqual(snapshot(), missing)

    def test_same_branch_edit_during_gate_does_not_report_checked(self):
        job = self.root / "gate-race"
        job.mkdir()
        ready = self.root / "read-before-edit"
        edited = self.root / "write-complete"
        actual_execute = live_worktree.loop._execute
        with patch.object(live_worktree.loop, "_execute", wraps=actual_execute) as execute:
            def substitute_executor(folder, lock, state, cmd, cwd, role, seconds, **kw):
                if role == "executor":
                    return "pass"
                return actual_execute(folder, lock, state, cmd, cwd, role, seconds, **kw)
            execute.side_effect = substitute_executor
            script = f"""
from pathlib import Path
import time
assert Path("input").read_text() == "original"
Path({str(ready)!r}).touch()
deadline = time.monotonic() + 5
while not Path({str(edited)!r}).exists() and time.monotonic() < deadline:
    time.sleep(.01)
assert Path({str(edited)!r}).exists()
"""
            gate = live_worktree.loop.Gate("slow-check", (sys.executable, "-I", "-c", script))

            def write_while_check_runs():
                deadline = time.monotonic() + 5
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(.01)
                if ready.exists():
                    (self.tree / "input").write_text("manual edit")
                    edited.touch()

            writer = threading.Thread(target=write_while_check_runs)
            writer.start()
            try:
                with patch.object(live_worktree, "gates", return_value=[gate]):
                    result = live_worktree.run(job, self.selected)
            finally:
                writer.join()
        self.assertTrue(edited.exists())
        self.assertEqual(result["checks"], {"slow-check": "pass"})
        self.assertEqual((result["status"], result["reason"]),
                         ("failed", "worktree_changed_during_checks"))
        self.assertNotIn("checked_sha256", result)
        self.assertEqual((self.tree / "input").read_text(), "manual edit")

    def test_gate_failure_keeps_work_and_index(self):
        (self.tree / "other").write_text("has trailing space \n")
        self.git(self.tree, "add", "other")
        result = self.run_job("two")
        self.assertEqual(result["status"],"failed",result)
        self.assertNotEqual(result["checks"]["staged-whitespace"],"pass")
        self.assertEqual((self.tree/"input").read_text(),"new")
        self.assertEqual(self.git(self.tree,"show",":other"),b"has trailing space \n")

    def test_refuses_wrong_scope_and_replaced_branch(self):
        with self.assertRaisesRegex(ValueError,"expected_current_worktree"):
            self.call("omo_engineer",{"task":"x","request_id":"x","project":"demo"})
        self.git(self.tree,"switch","-qc","different")
        with self.assertRaisesRegex(ValueError,"worktree_changed"):
            self.call("omo_engineer",{"task":"x","request_id":"x"})

    def test_manual_session_start_resume_and_finish_in_the_same_worktree(self):
        from test_session_commands import commands
        (self.home / "case").write_text("ok")
        file = self.root / "selection"
        def slash(verb, args):
            return commands.handle(self.call, file, verb, args)
        slash("omo_new", "Review the fixture")
        ident = file.read_text()
        def idle():
            state = self.call("omo_wait", {"run_id":ident, "timeout_seconds":5})
            self.assertEqual(state["progress"]["waiting"], "idle", state)
            return state["pending"][0]["turn"]
        self.assertEqual(idle(), 1)
        self.assertIn(ident, slash("omo", "list"))
        self.assertIn("queued", slash("omo", "resume " + ident[:8] + " explain the result"))
        self.assertEqual(idle(), 2)
        self.assertIn("queued", slash("omo", "finish"))
        until = time.monotonic() + 10
        while time.monotonic() < until:
            state = self.call("job_status", {"run_id": ident})
            if state["status"] == "checked":
                break
            time.sleep(.1)
        self.assertEqual(state["status"], "checked", state)
        frames = [json.loads(line) for line in (self.home/"trace").read_text().splitlines()]
        self.assertEqual(sum("argv" in frame for frame in frames), 1)
        self.assertEqual(sum(frame.get("type") == "prompt" for frame in frames), 2)
        self.git(self.tree, "switch", "-qc", "another")
        self.assertEqual(server.call(self.control,"omo_sessions",{},selected=binding(self.tree))["total"],0)

    @unittest.skipUnless(shutil.which("go", path=GATE_PATH), "go is not on the controller's trusted gate path")
    def test_real_go_checks_on_existing_checkout(self):
        (self.tree / "go.mod").write_text("module fixture.invalid/local\n\ngo 1.22\n")
        (self.tree / "sum.go").write_text("package local\nfunc Sum(a,b int) int { return a+b }\n")
        (self.tree / "sum_test.go").write_text('package local\nimport "testing"\nfunc TestSum(t *testing.T){if Sum(1,2)!=3{t.Fatal("sum")}}\n')
        result = self.run_job("go")
        self.assertEqual(result["status"],"checked",result)
        self.assertEqual(result["checks"]["go-build"],"pass")
        self.assertEqual(result["checks"]["go-test"],"pass")

    @unittest.skipUnless(importlib.util.find_spec("hermes_bootstrap"), "installed Hermes interpreter required")
    def test_hermes_stdio_session_cwd_selects_only_its_worktree(self):
        import hermes_bootstrap
        from agent.runtime_cwd import set_session_cwd, reset_session_cwd
        from tools.mcp.transport import _stdio_launch
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        other = self.task / "other"
        self.git(self.main, "worktree", "add", "-qb", "other", str(other))
        for tree in (self.tree, other):
            authorize(self.control, binding(tree))
        async def chat(tree, request_id):
            token = set_session_cwd(str(tree))
            try:
                command, env, cwd = _stdio_launch({"command":sys.executable, "env":{
                    "COMMITVERDICT_OMO_HOME": str(self.home), "COMMITVERDICT_OMO_BIN": str(self.binary)}})
            finally:
                reset_session_cwd(token)
            self.assertEqual(Path(cwd), tree)
            params = StdioServerParameters(command=command,args=["-I",server.__file__,str(self.control)],env=env,cwd=cwd)
            async with stdio_client(params) as (r,w), ClientSession(r,w) as client:
                await client.initialize()
                tool = next(t for t in (await client.list_tools()).tools if t.name=="omo_engineer")
                self.assertEqual(tool.input_schema["properties"]["project"]["enum"],["current"])
                async def call(name, args):
                    result = await client.call_tool(name, args)
                    self.assertFalse(result.is_error,result.content)
                    return json.loads(result.content[0].text)
                result = await call("omo_engineer",{"task":"Update input","request_id":request_id})
                result = await call("omo_wait",{"run_id":result["run_id"],"timeout_seconds":15})
                self.assertEqual((result["status"],result["worktree"]),("checked",str(tree)),result)
                return result["run_id"]
        async def concurrent_chats():
            a,b = await asyncio.gather(chat(self.tree,"same-card"), chat(other,"same-card"))
            self.assertNotEqual(a,b)
        asyncio.run(concurrent_chats())

    def test_ordinary_repository_root_subdirectory_and_plain_folder(self):
        selected = binding(self.main)
        self.assertEqual((selected["root"], selected["branch"]), (str(self.main), self.git(self.main,"branch","--show-current").decode().strip()))
        (self.main / "pkg/deep").mkdir(parents=True)
        self.assertEqual(select_workspace(self.main / "pkg/deep"), selected)
        with self.assertRaisesRegex(ValueError, "invalid_worktree"):
            binding(self.main / "pkg")
        plain = self.root / "plain"
        plain.mkdir()
        self.assertIsNone(select_workspace(plain))
        self.assertIsNone(session_binding(self.control, plain))
        self.assertIsNone(session_binding(self.control, self.main / "pkg"))
        authorize(self.control, selected)
        self.assertEqual(session_binding(self.control, self.main / "pkg"), selected)
        self.git(self.main, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(self.main), "vendor/self")
        self.assertIsNone(select_workspace(self.main / "vendor/self"))

    def test_refused_consent_in_ordinary_repository_opens_plain_chat(self):
        for tty in (False, True):
            with patch("sys.stdin.isatty", return_value=tty), patch("builtins.input", return_value="n"), \
                    patch("os.chdir") as chdir:
                self.assertEqual(setup_hermes.chat_workspace(["--in", str(self.main), "-q", "hi"], self.control),
                                 ["--in", str(self.main), "-q", "hi"])
            chdir.assert_not_called()
        self.assertIsNone(session_binding(self.control, self.main))

    def fake_extension(self, runtime):
        ext = self.root / "fake-extension"
        ext.mkdir(exist_ok=True)
        (ext / "extension.json").write_text(json.dumps({"name": "fake", "workspace": "select.py", "strict": True,
                                                        "label": "Fake", "toolsets": ["mcp-fake"]}))
        (ext / "select.py").write_text(f"def select(path):\n    return {str(self.tree)!r} if str(path) == {str(self.task)!r} else None\n")
        runtime.mkdir(parents=True, exist_ok=True)
        (runtime / "extensions.json").write_text(json.dumps([str(ext)]))
        return runtime / "extensions.json"

    def test_extension_install_seeds_skills_links_plugins_and_registers_mcp(self):
        ext = self.root / "ext"
        (ext / "skills/demo").mkdir(parents=True)
        (ext / "skills/demo/SKILL.md").write_text("demo")
        (ext / "plugin").mkdir()
        manifest = {"name": "demo", "skills": {"misc/demo": "skills/demo"}, "plugins": {"demo": "plugin"},
                    "mcp_servers": {"demo": {"script": "server.py", "env": ["DEMO_ROOT"]}}}
        (ext / "extension.json").write_text(json.dumps(manifest))
        profile, runtime = self.root / "profile", self.root / "runtime"
        profile.mkdir()
        runtime.mkdir()
        calls, enabled = [], ["omo-sessions"]
        def hermes(args):
            calls.append(args)
            if args[:2] == ["config", "set"] and args[2] == "plugins.enabled":
                enabled[:] = json.loads(args[3])
            return "notice\n" + json.dumps(enabled) if args[:2] == ["config", "get"] else ""
        with patch.multiple(setup_hermes, PROFILE=profile, RUNTIME=runtime, EXTENSIONS=runtime / "extensions.json",
                            run_hermes=hermes), patch.dict(os.environ, DEMO_ROOT="/data"):
            for _ in range(2):
                setup_hermes.install_extensions([str(ext)])
            self.assertEqual(setup_hermes.extensions(), [(ext, manifest)])
            with patch.dict(os.environ, DEMO_ROOT=""), self.assertRaises(SystemExit):
                setup_hermes.install_extensions([str(ext)])
        self.assertEqual((profile / "skills/misc/demo/SKILL.md").read_text(), "demo")
        self.assertEqual((profile / "plugins/demo").resolve(), ext / "plugin")
        self.assertEqual(enabled, ["omo-sessions", "demo"])
        sets = [c for c in calls if c[:3] == ["config", "set", "plugins.enabled"]]
        self.assertEqual(len(sets), 1)
        servers = [c for c in calls if c[:3] == ["config", "set", "mcp_servers.demo"]]
        entry = json.loads(servers[0][3])
        self.assertEqual(entry["args"][1:], [str(ext / "server.py"), str(runtime / "control")])
        self.assertEqual((entry["env"]["DEMO_ROOT"], entry["env"]["COMMITVERDICT_ROOT"]), ("/data", str(setup_hermes.ROOT)))

    def test_strict_workspace_extension_refuses_unbound_chat(self):
        with patch.object(setup_hermes, "EXTENSIONS", self.fake_extension(self.root / "runtime")):
            self.assertEqual(setup_hermes.resolve_workspace(self.task), (binding(self.tree), setup_hermes.extensions()[0][1]))
            self.assertEqual(setup_hermes.resolve_workspace(self.main), (binding(self.main), {}))
            with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", return_value="n"), \
                    self.assertRaises(SystemExit):
                setup_hermes.chat_workspace(["--in", str(self.task)], self.control)
            with self.assertRaises(SystemExit):
                setup_hermes.chat_workspace(["--in", str(self.task), "--allow-omo-context", "-w"], self.control)

    def launcher(self):
        # Use the shipped entrypoint and a recording CLI in place of inference.
        install = self.root / "launcher"
        install.mkdir()
        root = Path(server.__file__).resolve().parents[1]
        for name in ("hermes", "commitverdict/__init__.py", "commitverdict/setup_hermes.py", "commitverdict/workspace.py"):
            (install / name).parent.mkdir(exist_ok=True)
            shutil.copy2(root / name, install / name)
        cli_dir = self.root / "bin"
        cli_dir.mkdir()
        cli = cli_dir / "hermes"
        cli.write_text("#!" + sys.executable + "\nimport os,sys,json; print(json.dumps([os.getcwd(),sys.argv[1:]]))")
        cli.chmod(0o700)
        env = dict(os.environ, PATH=os.pathsep.join((str(install), str(cli_dir), os.environ["PATH"])))
        def launch(command, cwd=self.task):
            return subprocess.run(["sh","-c",command],cwd=cwd,env=env,capture_output=True,
                                  text=True,stdin=subprocess.DEVNULL,timeout=8)
        return launch

    def test_short_command_in_ordinary_repository_pins_its_root_after_consent(self):
        launch = self.launcher()
        (self.main / "pkg").mkdir()
        result = launch("hermes", self.main / "pkg")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--in", json.loads(result.stdout)[1])
        for command in ("hermes --allow-omo-context", "hermes"):
            result = launch(command, self.main / "pkg")
            self.assertEqual(result.returncode, 0, result.stderr)
            cwd, args = json.loads(result.stdout)
            self.assertEqual((cwd, args[0], args[-2:]), (str(self.main), "chat", ["--in", str(self.main)]))

    def test_short_command_resolves_through_registered_extension(self):
        launch = self.launcher()
        self.fake_extension(self.root / "launcher/.runtime")
        self.assertNotEqual(launch("hermes").returncode, 0)
        for command in ("hermes --allow-omo-context","hermes"):
            result = launch(command)
            self.assertEqual(result.returncode,0,result.stderr)
            cwd,args = json.loads(result.stdout)
            self.assertEqual(cwd,str(self.tree))
            self.assertEqual(args[-2:],["--in",str(self.tree)])
            self.assertEqual(args[:2],["chat","--toolsets"])
            self.assertIn("mcp-fake", args[2].split(","))

    def test_busy_worktree_and_cancel_leave_user_files(self):
        (self.home / "case").write_text("worker_kill")
        (self.tree / "private-note").write_text("in progress")
        first = self.call("omo_engineer",{"task":"Hold","request_id":"first"})
        deadline = time.monotonic() + 8
        while not (self.home / "ready").exists() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue((self.home / "ready").exists())
        busy = self.run_job("second")
        self.assertEqual((busy["status"],busy["reason"]),("failed","worktree_busy"))
        self.call("job_cancel",{"run_id":first["run_id"]})
        while time.monotonic() < deadline:
            state = self.call("job_status",{"run_id":first["run_id"]})
            if state["status"]=="cancelled":
                break
            time.sleep(.05)
        self.assertEqual(state["status"],"cancelled")
        self.assertEqual((self.tree/"private-note").read_text(),"in progress")
        self.assertEqual(self.git(self.tree,"branch","--show-current").strip(), b"task-1")
