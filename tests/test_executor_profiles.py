"""Registered executor selection and CLI adapter: no live model requests."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from commitverdict import server
from commitverdict.executors import codex_task, profiles


class EventsTests(unittest.TestCase):
    def test_usage_is_normalized_without_imputing_missing(self):
        self.assertEqual(codex_task.usage_counts({"input_tokens": 31, "output_tokens": 9,
                         "cached_input_tokens": 20, "reasoning_output_tokens": 6}),
                         {"input": 31, "output": 9, "cacheRead": 20, "total": 40})
        self.assertEqual(codex_task.usage_counts({"input_tokens": -1, "output_tokens": True}), {})

    def test_success_requires_one_completed_turn_and_zero_exit(self):
        for events, rc in ([], 0), ([b'{"type":"turn.failed"}'], 0), (
            [b'{"type":"turn.completed","usage":{}}'], 1
        ), ([b'{"type":"turn.completed","usage":{}}', b'{"type":"error"}'], 0):
            with self.subTest(events=events, rc=rc):
                parser = codex_task.Events()
                for event in events:
                    parser.consume(event)
                with self.assertRaises(codex_task.AdapterFailure):
                    parser.result(rc)
        parser = codex_task.Events()
        parser.consume(b'{"type":"turn.completed","usage":{}}')
        self.assertEqual(parser.result(0), {})
        with self.assertRaises(codex_task.AdapterFailure):
            parser.consume(b'{"type":"turn.completed","usage":{}}')
        with self.assertRaises(codex_task.AdapterFailure):
            codex_task.Events().consume(b"not JSON")

    def test_adapter_environment_and_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            work, home = root / "work", root / "auth"
            work.mkdir(); home.mkdir(mode=0o700)
            binary = root / "fake"
            binary.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
            binary.chmod(0o700)
            spec = {"kind":"codex-cli","binary":str(binary),"home":str(home),"model":"fixture",
                    "task":"Update the fixture","allow_cloud_context":True}
            with self.assertRaisesRegex(codex_task.AdapterFailure, "rpc_deadline"):
                codex_task.invoke(spec, work, time.time()+0.2, ["input"])
            (work / ".codex").mkdir()
            with self.assertRaisesRegex(ValueError, "project_config"):
                codex_task.command(spec, work)


class CodexRegisteredJob(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "input").write_text("base")
        (self.repo / "unrelated").write_text("preserve")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD").strip()
        self.control = self.root / "control"
        (self.control / "jobs").mkdir(parents=True)
        self.home = self.root / "dedicated-auth"; self.home.mkdir(mode=0o700)
        self.fake = self.root / "codex-fixture"
        self.spec = {"kind":"codex-cli","binary":str(self.fake),"home":str(self.home),
                     "model":"fixture-model","task":"Update the fixture","allow_cloud_context":True}
        py = [sys.executable,"-I","-c"]
        self.job = {"repo":str(self.repo),"executor":self.spec,"allowed_paths":["input"],"max_attempts":1,
                    "gates":[{"name":"behavior","argv":py+["assert open('input').read() == 'new'"]}],
                    "reviewer":{"name":"independent","argv":py+["assert open('unrelated').read() == 'preserve'"]},
                    "step_seconds":15,"total_seconds":45}
        self.program()

    def git(self, *args):
        return subprocess.check_output(["git","-c","core.hooksPath=/dev/null","-c","user.name=Test",
                                        "-c","user.email=test@example.invalid",*args],cwd=self.repo,text=True)
    def program(self, mode="success"):
        script = f"""#!{sys.executable}
import json, os, pathlib, sys
args=sys.argv[1:]
assert args[:3]==["--ask-for-approval","never","exec"]
assert "--json" in args and "--ephemeral" in args and "--ignore-user-config" in args
assert args[args.index("--disable")+1]=="hooks"
assert args[args.index("--sandbox")+1]=="workspace-write"
assert "sandbox_workspace_write.network_access=false" in args and "mcp_servers={{}}" in args
assert "--dangerously-bypass-approvals-and-sandbox" not in args
assert args[-1]=="-" and args[args.index("-m")+1]=="fixture-model"
assert os.environ["CODEX_HOME"]=={str(self.home)!r}
assert os.environ.get("OPENAI_API_KEY") is None
assert os.environ["HOME"] != os.environ["CODEX_HOME"]
prompt=sys.stdin.read()
assert 'Allowed write paths: ["input"]' in prompt and "Update the fixture" in prompt
pathlib.Path("input").write_text("new")
if {mode!r}=="scope": pathlib.Path("unrelated").write_text("wrong")
if {mode!r}=="hang":
 import time; time.sleep(30)
if {mode!r}=="failed":
 print(json.dumps({{"type":"turn.failed","error":{{"message":"private synthetic marker"}}}}))
else:
 print(json.dumps({{"type":"thread.started","thread_id":"fixture"}}))
 print(json.dumps({{"type":"turn.completed","usage":{{"input_tokens":31,"output_tokens":9,"cached_input_tokens":20}}}}))
"""
        self.fake.write_text(script); self.fake.chmod(0o700)
    def save_job(self):
        (self.control / "jobs" / "codex.json").write_text(json.dumps(self.job))
    def submit(self, key="one"):
        self.save_job()
        return server.call(self.control,"job_start",{"job":"codex","request_id":key})["run_id"]
    def wait(self, ident):
        for _ in range(200):
            r=server.call(self.control,"job_status",{"run_id":ident})
            if r["status"] not in ("running","queued","interrupted","cancelling"):
                return r
            time.sleep(0.1)
        self.fail("registered job did not complete")
    def assert_original(self):
        self.assertEqual((self.repo/"input").read_text(),"base")
        self.assertEqual((self.repo/"unrelated").read_text(),"preserve")
        self.assertEqual(self.git("rev-parse","HEAD").strip(),self.base)
        self.assertFalse(self.git("status","--porcelain"))
    def test_registered_codex_snapshot_gate_and_receipt(self):
        with patch.dict(os.environ, OPENAI_API_KEY="synthetic-not-a-real-key"):
            ident = self.submit()
        result=self.wait(ident)
        self.assertEqual(result["status"],"accepted",result)
        self.assertEqual(result["executor"],"codex-cli")
        self.assertEqual(result["requested_model"],"fixture-model")
        snapshot=json.loads((self.control/"runs"/ident/"executor-profile.json").read_text())
        self.assertEqual(snapshot["allowed_paths"],["input"])
        events=json.loads((self.control/"runs"/ident/"run"/"state.json").read_text())["events"]
        metrics=next(e["metrics"] for e in events if e["stage"]=="executor_result")
        self.assertEqual(metrics["tokens"],{"input":31,"output":9,"cacheRead":20,"total":40})
        self.assertEqual(self.submit(),ident)
        self.assert_original()
    def test_failure_after_edit_is_rejected_without_retry(self):
        self.program("failed")
        ident=self.submit();result=self.wait(ident)
        self.assertNotEqual(result["status"],"accepted",result)
        self.assertEqual(result["attempt"],1)
        raw=(self.control/"runs"/ident/"run"/"state.json").read_text()
        self.assertNotIn("private synthetic marker",raw)
        self.assert_original()
    def test_unsanctioned_diff_is_never_accepted(self):
        self.program("scope")
        result=self.wait(self.submit())
        self.assertNotEqual(result["status"],"accepted",result)
        self.assert_original()
    def test_cancel_active_adapter_leaves_original_unchanged(self):
        self.program("hang")
        ident=self.submit()
        for _ in range(100):
            state=self.control/"runs"/ident/"run"/"state.json"
            if state.exists() and any(e["stage"]=="executor" for e in json.loads(state.read_text())["events"]):
                break
            time.sleep(0.05)
        else:
            self.fail("executor did not start")
        server.call(self.control,"job_cancel",{"run_id":ident})
        self.assertEqual(self.wait(ident)["status"],"cancelled")
        self.assert_original()

    def test_invalid_profile_no_dispatch(self):
        for updates in ({"isolation":"docker"},{"native_baseline_task":"other"},{"max_attempts":2},{"routes":[]},{"workflow_risk":{"rules":[]}},{"worktree_binding":{}}):
            data=dict(self.job,**updates)
            with self.assertRaisesRegex(ValueError,"executor_registered_direct_only"):
                profiles.normalize_job(data,self.root/"placeholder")
        denied={**self.spec,"allow_cloud_context":False}
        with self.assertRaisesRegex(ValueError,"invalid_executor_profile"):
            profiles.validate(denied)
        self.save_job()
        with self.assertRaisesRegex(ValueError,"executor_registered_direct_only"):
            server.call(self.control,"omo_engineer",{"project":"codex","task":"override","request_id":"bad"})
        self.assertFalse((self.control/"runs").exists())
