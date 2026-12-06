import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid

from harness.omo.native import Native, NativeError
from harness.controller import worker
from harness.controller.worker import (ANSWER_LIMIT, BAD_JSON, BAD_SHAPE, InvalidAnswer,
                                       parse_candidate, parse_review, route, target)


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
        canned=Path(__file__).with_name("answer")
        data=dict(text=canned.read_text(encoding="utf-8") if canned.exists() else json.dumps({"content":"fixed"}))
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

    def assertRejected(self, code, parse, answer):
        with self.assertRaises(InvalidAnswer) as caught:
            parse(answer)
        self.assertEqual(caught.exception.args, (code,))

    def test_candidate_parser(self):
        source = 'print("```")\n```json\n{"content":"x"}\n```\n'
        escaped = json.dumps({"content": source})
        for answer, expected in ((escaped, source), ("```json\n" + escaped + "\n```", source),
                                 (" \n```json\r\n{\"content\":\"a\"}\r\n```\n", "a"),
                                 (json.dumps({"content": "\u00e9"}, ensure_ascii=False), "\u00e9"),
                                 (json.dumps({"content": "a" * 128000}), "a" * 128000)):
            with self.subTest(answer=answer[:40]):
                self.assertEqual(parse_candidate(answer), expected.encode())
        for answer in ('SECRET {"content":"a"}', '{"content":"a"} {"content":"b"}',
                       '{"content":"a"}\n{"content":"b"}', '{"content":"a","content":"b"}',
                       '{"content":"a","x":NaN}', '```\n{"content":"a"}\n```', '```json\n{"content":"a"}',
                       'prose\n```json\n{"content":"a"}\n```', '```json\n{"content":"a"}\n```\nprose',
                       '```json\n{"content":"a"}\n```\n```json\n{"content":"b"}\n```',
                       '[' * 100000, '{"content":"' + "a" * ANSWER_LIMIT + '"}', ''):
            with self.subTest(answer=answer[:40]):
                self.assertRejected(BAD_JSON, parse_candidate, answer)
        for answer in ('[]', '"a"', '{}', '{"content":1}', '{"content":null}', '{"Content":"a"}',
                       '{"content":"a","extra":1}', '{"content":"\\ud800"}',
                       json.dumps({"content": "a" * 128001})):
            with self.subTest(answer=answer[:40]):
                self.assertRejected(BAD_SHAPE, parse_candidate, answer)

    def test_review_parser(self):
        self.assertIs(parse_review('{"approved":true}'), True)
        self.assertIs(parse_review(' {"approved": false}\n'), False)
        for answer in ('```json\n{"approved":true}\n```', '{"approved":true,"approved":true}',
                       '{"approved":true} {}', 'approved'):
            with self.subTest(answer=answer):
                self.assertRejected(BAD_JSON, parse_review, answer)
        for answer in ('{"approved":1}', '{"approved":"true"}', '{"approved":true,"why":"ok"}',
                       '{}', 'true', '[{"approved":true}]'):
            with self.subTest(answer=answer):
                self.assertRejected(BAD_SHAPE, parse_review, answer)

    def config(self, answer):
        (self.root/"answer").write_text(answer, encoding="utf-8")
        (self.root/"a.txt").write_text("old")
        return {"task":"sample","file":"a.txt","omo":str(self.bin),
                "model":{"url":"http://127.0.0.1:1/v1","id":"ok",
                         "cost":dict(input=1,output=2,cacheRead=1,cacheWrite=1)}}

    def test_worker_writes_only_accepted_candidate_and_always_reports_usage(self):
        from contextlib import chdir
        from unittest.mock import patch
        (self.root/"b.txt").write_text("untouched")
        stats = self.root/"measurement"
        cases = (("executor", '```json\n{"content":"fixed"}\n```', 0, "fixed"),
                 ("executor", 'Here: {"content":"fixed"}', BAD_JSON, "old"),
                 ("executor", '{"content":"fixed","note":"x"}', BAD_SHAPE, "old"),
                 ("review", '{"approved":true}', 0, "old"),
                 ("review", '{"approved":false}', 1, "old"),
                 ("review", '{"approved":"yes"}', BAD_SHAPE, "old"))
        for role, answer, code, content in cases:
            with self.subTest(role=role, answer=answer), chdir(self.root), \
                    patch.dict(os.environ, HARNESS_ROLE=role, HARNESS_METRICS_FILE=str(stats)):
                stats.unlink(missing_ok=True)
                config = self.config(answer)
                if code in (0, 1):
                    self.assertEqual(worker.perform(config), code)
                else:
                    self.assertRejected(code, worker.perform, config)
                self.assertEqual(Path("a.txt").read_text(), content)
                self.assertEqual(Path("b.txt").read_text(), "untouched")
                self.assertEqual(json.loads(stats.read_text()), {"tokens":{"total":8},"cost":0.05})

    def test_cli_exit_codes_distinguish_rejected_answers_without_echoing_them(self):
        for answer, code in (('{"content":"SECRET"}', 0), ('SECRET {', BAD_JSON),
                             ('{"content":"SECRET","x":1}', BAD_SHAPE)):
            with self.subTest(code=code):
                config = self.root/"config.json"
                config.write_text(json.dumps(self.config(answer)))
                run = subprocess.run([sys.executable, worker.__file__, str(config)], cwd=self.root,
                                     env=dict(os.environ, HARNESS_ROLE="executor"),
                                     capture_output=True, timeout=30)
                self.assertEqual((run.returncode, run.stdout, run.stderr), (code, b"", b""))
                self.assertEqual((self.root/"a.txt").read_text(), "SECRET" if code == 0 else "old")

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
