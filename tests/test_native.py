import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
import uuid

from harness.omo.native import Native, NativeError
from harness.controller.worker import route, target


FIXTURE = '''#!/usr/bin/env python3
import json,sys
from pathlib import Path
home = Path.home()
model = json.loads((home/".omo/agent/models.json").read_text())["providers"]["harness"]["models"][0]["id"]
for line in sys.stdin:
    cmd=json.loads(line)
    kind=cmd["type"]
    def emit(**fields):
        print(json.dumps(fields), flush=True)
    data={}
    if kind=="get_protocol_info":
        data=dict(protocolVersion=1,mode="classic")
    if kind=="get_project_trust":
        data=dict(projectTrusted=False)
    if kind=="get_state":
        data=dict(model=dict(id=model,provider="harness"),effectivePermissionPreset="read-only",permissionPresetStatus="applied")
    if kind=="get_session_stats":
        data={"tokens":{"total":8},"cost":0.05}
    if kind=="get_last_assistant_text":
        data=dict(text=json.dumps({"content":"fixed"}))
    if kind=="prompt":
        if model=="eof": sys.exit()
        if model=="hang":
            import time; time.sleep(10)
        emit(type="agent_start")
        emit(type="agent_end",aborted=model=="abort")
        if model=="retry":
            emit(type="agent_start");emit(type="agent_end",failure={"category":"auth"})
        emit(type="agent_settled")
    emit(id="unrelated",type="response",command=kind,success=False)
    emit(id=cmd["id"],type="response",command=kind,success=True,data=data)
'''


class NativeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "fake-omo"
        self.bin.write_text(FIXTURE)
        self.bin.chmod(0o700)

    def client(self, model, seconds=5):
        return Native(self.root, model={"url":"http://127.0.0.1:1/v1","id":model},
                      binary=str(self.bin), seconds=seconds)

    def test_interleaved_events_before_ack(self):
        with self.client("ok") as rpc:
            self.assertEqual(json.loads(rpc.prompt("brief")), {"content":"fixed"})

    def test_failure_eof_and_deadline(self):
        for model, expected in (("retry","turn_failed"), ("abort","turn_failed"),
                                ("eof","rpc_eof"), ("hang","rpc_deadline")):
            with self.subTest(model=model), self.assertRaisesRegex(NativeError, expected):
                with self.client(model, seconds=0.6 if model=="hang" else 5) as rpc:
                    rpc.prompt("brief")
            self.assertIsNotNone(rpc.process.poll())

    def test_worker_writes_only_selected_file_and_reports_priced_usage(self):
        from contextlib import chdir
        from unittest.mock import patch
        from harness.controller.worker import perform
        with chdir(self.root):
            Path("a.txt").write_text("old")
            Path("b.txt").write_text("untouched")
            stats = self.root/"measurement"
            config = {"task":"sample","file":"a.txt","omo":str(self.bin),
                      "model":{"url":"http://127.0.0.1:1/v1","id":"ok",
                               "cost":dict(input=1,output=2,cacheRead=1,cacheWrite=1)}}
            with patch.dict(os.environ,HARNESS_ROLE="executor",HARNESS_METRICS_FILE=str(stats)):
                self.assertEqual(perform(config),0)
            self.assertEqual(Path("a.txt").read_text(),"fixed")
            self.assertEqual(Path("b.txt").read_text(),"untouched")
            self.assertEqual(json.loads(stats.read_text()),{"tokens":{"total":8},"cost":0.05})

    def test_route_and_scope(self):
        model = {"url":"https://example.invalid/v1","id":"demo"}
        with self.assertRaisesRegex(ValueError,"authorization"):
            route({"model":model})
        self.assertEqual(route({"model":model,"allow_external_transfer":True}),model)
        with self.assertRaisesRegex(ValueError,"HTTPS"):
            route({"model":dict(model,url="http://127.0.0.1/v1",key_file="/secret")})
        with self.assertRaises(ValueError):
            target("../config")

    @unittest.skipUnless(shutil.which("omo"), "OmO absent")
    def test_real_native_session_reopen_abort_and_resume(self):
        session = str(uuid.uuid4())
        model = dict(url="http://127.0.0.1:1/v1", id="smoke")
        for _ in range(2):
            with Native(self.root / "real", model=model, session=session) as rpc:
                state = rpc.status()
                self.assertEqual(state["sessionId"], session)
                self.assertFalse(state["isStreaming"])
                self.assertEqual(state["model"]["provider"], "harness")
                self.assertEqual(state["effectivePermissionPreset"], "read-only")
                self.assertIsInstance(rpc.cancel(), dict)
                result = rpc.resume()
                self.assertFalse(result["turnStarted"])
                self.assertFalse(result["resumed"])
