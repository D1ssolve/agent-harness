import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid

from commitverdict.omo.native import Native, NativeError
from commitverdict.controller import worker
from commitverdict.controller.worker import (ANSWER_LIMIT, BAD_JSON, BAD_SHAPE, CANDIDATE_LIMIT, NO_MATCH,
                                       STALE_TARGET, InvalidAnswer, parse_candidate, parse_exact,
                                       parse_review, route, target)

# A larger CRLF, non-ASCII file whose single edit site sits between untouched lines.
SOURCE = ("# header\r\n" + "".join(f"row {i}: caf\u00e9\r\n" for i in range(300))
          + "def f(a, b):\r\n    return a - b\r\n" + "tail \u2603\r\n").encode()
OLD, NEW = "    return a - b\r\n", "    return a + b\r\n"
EXPECTED = SOURCE.replace(OLD.encode(), NEW.encode())


def exact(old, new):
    return json.dumps({"old": old, "new": new})


FIXTURE = '''#!/usr/bin/env python3
import json,sys
from pathlib import Path
home = Path.home()
model = json.loads((home/".omo/agent/models.json").read_text())["providers"]["commitverdict"]["models"][0]["id"]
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
        data=dict(model=dict(id=model,provider="commitverdict"),effectivePermissionPreset="read-only",permissionPresetStatus="applied")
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
                    patch.dict(os.environ, COMMITVERDICT_ROLE=role, COMMITVERDICT_METRICS_FILE=str(stats)):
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
                                     env=dict(os.environ, COMMITVERDICT_ROLE="executor"),
                                     capture_output=True, timeout=30)
                self.assertEqual((run.returncode, run.stdout, run.stderr), (code, b"", b""))
                self.assertEqual((self.root/"a.txt").read_text(), "SECRET" if code == 0 else "old")

    def test_exact_parser(self):
        self.assertEqual(EXPECTED.count(b"\r\n"), SOURCE.count(b"\r\n"))
        for answer in (exact(OLD, NEW), "```json\n" + exact(OLD, NEW) + "\n```",
                       json.dumps({"new": NEW, "old": OLD}, ensure_ascii=False)):
            with self.subTest(answer=answer[:40]):
                self.assertEqual(parse_exact(answer, SOURCE), EXPECTED)
        self.assertEqual(parse_exact(exact("caf\u00e9\r\ndef", "cafe\r\ndef"), SOURCE),
                         SOURCE.replace("caf\u00e9\r\ndef".encode(), b"cafe\r\ndef"))
        self.assertEqual(parse_exact(exact("y", "z" * CANDIDATE_LIMIT), b"y"), b"z" * CANDIDATE_LIMIT)
        # Absent (including only after newline normalization or unescaping) or ambiguous old text.
        for old, original in (("return a * b", SOURCE), ("    return a - b\n", SOURCE),
                              ("    return a - b\\r\\n", SOURCE), ("cafe", SOURCE), ("Return A - B", SOURCE),
                              ("aa", b"aaa"), ("abab", b"xababab"), ("ab", b"ab-ab"), ("row 1", SOURCE)):
            with self.subTest(old=old, original=original[:20]):
                self.assertRejected(NO_MATCH, lambda answer: parse_exact(answer, original), exact(old, "q"))
        for answer in ('{"old":"a","new":"b"', '{"old":"a","old":"a","new":"b"}', 'Here: ' + exact(OLD, NEW),
                       '```\n' + exact(OLD, NEW) + '\n```', exact(OLD, NEW) + '\n' + exact(OLD, NEW),
                       '{"old":"' + "a" * ANSWER_LIMIT + '","new":"b"}', ''):
            with self.subTest(answer=answer[:40]):
                self.assertRejected(BAD_JSON, lambda answer: parse_exact(answer, SOURCE), answer)
        for answer in ('{"content":"x"}', '{"old":"a"}', '{"new":"b"}', '{"old":1,"new":"b"}',
                       '{"old":"a","new":null}', '["a","b"]', exact("", "x"), exact(OLD, OLD),
                       json.dumps({"old": OLD, "new": NEW, "file": "a.txt"}),
                       json.dumps({"old": OLD, "new": NEW, "path": "b.txt"}), '{"old":"\\ud800","new":"b"}'):
            with self.subTest(answer=answer[:40]):
                self.assertRejected(BAD_SHAPE, lambda answer: parse_exact(answer, SOURCE), answer)
        self.assertRejected(BAD_SHAPE, lambda answer: parse_exact(answer, b"xy"), exact("y", "z" * CANDIDATE_LIMIT))

    def exact_config(self, answer, content=SOURCE):
        config = self.config(answer)
        (self.root/"a.txt").write_bytes(content)
        return dict(config, edit_mode="exact_replace")

    def stub_native(self, answer, during=None):
        """In-process Native stand-in recording the brief and optionally mutating files mid-call."""
        briefs = []

        class Stub:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def prompt(self, brief):
                briefs.append(json.loads(brief))
                if during:
                    during()
                return answer

            def command(self, name):
                return {}

        return Stub, briefs

    def test_exact_worker_writes_only_unique_replacement(self):
        from contextlib import chdir
        from unittest.mock import patch
        (self.root/"b.txt").write_text("untouched")
        cases = (("```json\n" + exact(OLD, NEW) + "\n```", 0, EXPECTED),
                 (exact("absent", "x"), NO_MATCH, SOURCE),
                 (exact("\r\n", "\n"), NO_MATCH, SOURCE),
                 (exact(OLD, OLD), BAD_SHAPE, SOURCE),
                 (json.dumps({"old": OLD, "new": NEW, "path": "b.txt"}), BAD_SHAPE, SOURCE),
                 ('{"content":"fixed"}', BAD_SHAPE, SOURCE),
                 ('Sure: ' + exact(OLD, NEW), BAD_JSON, SOURCE))
        for answer, code, content in cases:
            with self.subTest(answer=answer[:40]), chdir(self.root), \
                    patch.dict(os.environ, COMMITVERDICT_ROLE="executor"):
                config = self.exact_config(answer)
                if code == 0:
                    self.assertEqual(worker.perform(config), 0)
                else:
                    self.assertRejected(code, worker.perform, config)
                self.assertEqual(Path("a.txt").read_bytes(), content)
                self.assertEqual(Path("b.txt").read_text(), "untouched")

    def test_exact_worker_rejects_target_drift_during_call(self):
        from contextlib import chdir
        from unittest.mock import patch
        file, real = self.root/"a.txt", self.root/"real.txt"

        def append():
            file.write_bytes(SOURCE + b"extra\r\n")

        def recreate():
            # Same bytes in a different file; the replacement exists before the original is freed.
            fresh = self.root/"fresh.txt"
            fresh.write_bytes(SOURCE)
            os.replace(fresh, file)

        def symlink():
            file.rename(real)
            file.symlink_to(real)

        def remove():
            file.unlink()

        for during, after in ((append, SOURCE + b"extra\r\n"), (recreate, SOURCE), (symlink, SOURCE), (remove, None)):
            with self.subTest(during=during.__name__), chdir(self.root), \
                    patch.dict(os.environ, COMMITVERDICT_ROLE="executor"):
                if file.is_symlink():
                    file.unlink()
                real.unlink(missing_ok=True)
                config = self.exact_config("x")
                stub, _ = self.stub_native(exact(OLD, NEW), during)
                with patch.object(worker, "Native", stub):
                    self.assertRejected(STALE_TARGET, worker.perform, config)
                if after is None:
                    self.assertFalse(file.exists())
                else:
                    self.assertEqual(file.read_bytes(), after)
                if real.exists():
                    self.assertEqual(real.read_bytes(), SOURCE)

    def test_exact_mode_is_explicit_opt_in_and_review_stays_strict(self):
        from contextlib import chdir, redirect_stderr, redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        legacy = SOURCE.decode().replace("\r\n", "\n")
        with chdir(self.root):
            for mode in ("EXACT_REPLACE", "exact-replace", "whole_file", "", None, True, ["exact_replace"]):
                with self.subTest(mode=mode), patch.dict(os.environ, COMMITVERDICT_ROLE="executor"):
                    config = dict(self.exact_config(exact(OLD, NEW)), edit_mode=mode)
                    stub, briefs = self.stub_native(exact(OLD, NEW))
                    with patch.object(worker, "Native", stub), self.assertRaisesRegex(ValueError, "edit mode"):
                        worker.perform(config)
                    self.assertEqual((briefs, Path("a.txt").read_bytes()), ([], SOURCE))
            # Exact mode shows the raw snapshot; legacy executor and reviewer keep their text view and contracts.
            for role, opt_in, answer, code, content in (
                    ("executor", True, exact(OLD, NEW), 0, SOURCE.decode()),
                    ("executor", False, exact(OLD, NEW), BAD_SHAPE, legacy),
                    ("executor", False, '{"content":"fixed"}', 0, legacy),
                    ("review", True, '{"approved":true}', 0, legacy),
                    ("review", True, '{"approved":false}', 1, legacy),
                    ("review", True, '```json\n{"approved":true}\n```', BAD_JSON, legacy),
                    ("review", True, exact(OLD, NEW), BAD_SHAPE, legacy)):
                with self.subTest(role=role, opt_in=opt_in, answer=answer[:30]), \
                        patch.dict(os.environ, COMMITVERDICT_ROLE=role):
                    config = self.exact_config(answer)
                    if not opt_in:
                        del config["edit_mode"]
                    stub, briefs = self.stub_native(answer)
                    with patch.object(worker, "Native", stub):
                        if code in (0, 1):
                            self.assertEqual(worker.perform(config), code)
                        else:
                            self.assertRejected(code, worker.perform, config)
                    self.assertEqual(set(briefs[0]), {"task", "filename", "content", "previous_check", "response"})
                    self.assertEqual(briefs[0]["content"], content)
            # Stable, silent exit codes for the new rejections and for a bad trusted edit_mode.
            for answer, during, mode, code in ((exact("absent", "x"), None, "exact_replace", NO_MATCH),
                                               (exact("row 1", "x"), None, "exact_replace", NO_MATCH),
                                               (exact(OLD, NEW), lambda: Path("a.txt").write_bytes(b"drift"),
                                                "exact_replace", STALE_TARGET),
                                               (exact(OLD, NEW), None, "fuzzy", 28)):
                with self.subTest(code=code, answer=answer[:30]), patch.dict(os.environ, COMMITVERDICT_ROLE="executor"):
                    path = self.root/"config.json"
                    path.write_text(json.dumps(dict(self.exact_config(answer), edit_mode=mode)))
                    stub, _ = self.stub_native(answer, during)
                    out, err = StringIO(), StringIO()
                    with patch.object(worker, "Native", stub), redirect_stdout(out), redirect_stderr(err):
                        self.assertEqual(worker.main(str(path)), code)
                    self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))
                    self.assertNotEqual(Path("a.txt").read_bytes(), EXPECTED)

    def anchored(self, answer, content=SOURCE, **changes):
        return {**self.exact_config(answer, content), "edit_anchor": OLD, **changes}

    def test_anchor_is_rejected_before_any_dispatch(self):
        from contextlib import chdir, redirect_stderr, redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        external = {"url": "https://example.invalid/v1", "id": "ok"}
        cases = ((lambda: self.anchored("x", edit_anchor="absent"), NO_MATCH),
                 (lambda: self.anchored("x", edit_anchor="row 1"), NO_MATCH),
                 (lambda: self.anchored("x", edit_anchor=OLD.replace("\r\n", "\n")), NO_MATCH),
                 (lambda: self.anchored("x", b"xaaa", edit_anchor="aa"), NO_MATCH),
                 (lambda: self.anchored("x", edit_anchor=""), 28),
                 (lambda: self.anchored("x", edit_anchor="\ud800"), 28),
                 (lambda: self.anchored("x", edit_anchor=None), 28),
                 (lambda: self.anchored("x", edit_anchor="a" * (CANDIDATE_LIMIT + 1)), 28),
                 (lambda: dict(self.config("x"), edit_anchor="old"), 28),
                 (lambda: self.anchored("x", model=dict(external, url="http://10.0.0.1:1/v1")), 28),
                 (lambda: self.anchored("x", model=external, allow_external_transfer=True), 28))
        for index, (make, code) in enumerate(cases):
            with self.subTest(case=index), chdir(self.root), patch.dict(os.environ, COMMITVERDICT_ROLE="executor"):
                path = self.root/"config.json"
                path.write_text(json.dumps(make()))
                before = Path("a.txt").read_bytes()
                out, err = StringIO(), StringIO()
                with patch.object(worker, "Native") as native, redirect_stdout(out), redirect_stderr(err):
                    self.assertEqual(worker.main(str(path)), code)
                native.assert_not_called()
                self.assertEqual((out.getvalue(), err.getvalue(), Path("a.txt").read_bytes()), ("", "", before))

    def test_anchor_executor_replaces_only_selected_fragment(self):
        from contextlib import chdir
        from unittest.mock import patch
        (self.root/"b.txt").write_text("untouched")
        loop = "http://127.0.0.1:1/v1"
        new = lambda text: json.dumps({"new": text})
        cases = ((loop, "```json\n" + new(NEW) + "\n```", 0, EXPECTED),
                 ("http://localhost:1/v1", new(NEW), 0, EXPECTED),
                 ("http://[::1]:1/v1", new(NEW), 0, EXPECTED),
                 (loop, exact(OLD, NEW), BAD_SHAPE, SOURCE),
                 (loop, new(OLD), BAD_SHAPE, SOURCE),
                 (loop, json.dumps({"new": NEW, "path": "b.txt"}), BAD_SHAPE, SOURCE),
                 (loop, '{"new":1}', BAD_SHAPE, SOURCE),
                 (loop, '{"new":"\\ud800"}', BAD_SHAPE, SOURCE),
                 (loop, new("z" * CANDIDATE_LIMIT), BAD_SHAPE, SOURCE),
                 (loop, "Sure: " + new(NEW), BAD_JSON, SOURCE))
        for url, answer, code, content in cases:
            with self.subTest(url=url, answer=answer[:30]), chdir(self.root), \
                    patch.dict(os.environ, COMMITVERDICT_ROLE="executor"):
                config = self.anchored(answer)
                config["model"] = dict(config["model"], url=url)
                stub, briefs = self.stub_native(answer)
                with patch.object(worker, "Native", stub):
                    if code == 0:
                        self.assertEqual(worker.perform(config), 0)
                    else:
                        self.assertRejected(code, worker.perform, config)
                self.assertEqual(Path("a.txt").read_bytes(), content)
                self.assertEqual(Path("b.txt").read_text(), "untouched")
                self.assertEqual(set(briefs[0]), {"task", "filename", "content", "selected_fragment",
                                                  "previous_check", "response"})
                self.assertEqual((briefs[0]["content"], briefs[0]["selected_fragment"]), (SOURCE.decode(), OLD))

    def test_anchor_executor_refuses_stale_target(self):
        from contextlib import chdir
        from unittest.mock import patch
        file = self.root/"a.txt"
        with chdir(self.root), patch.dict(os.environ, COMMITVERDICT_ROLE="executor"):
            config = self.anchored("x")
            stub, _ = self.stub_native(json.dumps({"new": NEW}), lambda: file.write_bytes(SOURCE + b"extra\r\n"))
            with patch.object(worker, "Native", stub):
                self.assertRejected(STALE_TARGET, worker.perform, config)
        self.assertEqual(file.read_bytes(), SOURCE + b"extra\r\n")

    def test_anchor_review_keeps_existing_brief_and_verdict(self):
        from contextlib import chdir
        from unittest.mock import patch
        # The reviewer sees the edited file, where the anchor may no longer occur.
        for content, answer, code in ((SOURCE, '{"approved":true}', 0), (EXPECTED, '{"approved":false}', 1),
                                      (EXPECTED, json.dumps({"new": NEW}), BAD_SHAPE)):
            with self.subTest(answer=answer), chdir(self.root), patch.dict(os.environ, COMMITVERDICT_ROLE="review"):
                config = self.anchored(answer, content)
                stub, briefs = self.stub_native(answer)
                with patch.object(worker, "Native", stub):
                    if code in (0, 1):
                        self.assertEqual(worker.perform(config), code)
                    else:
                        self.assertRejected(code, worker.perform, config)
                self.assertEqual(set(briefs[0]), {"task", "filename", "content", "previous_check", "response"})
                self.assertEqual(briefs[0]["content"], content.decode().replace("\r\n", "\n"))
                self.assertEqual(Path("a.txt").read_bytes(), content)

    def test_exact_cli_no_match_is_silent(self):
        config = self.root/"config.json"
        config.write_text(json.dumps(dict(self.config(exact("SECRET", "x")), edit_mode="exact_replace")))
        run = subprocess.run([sys.executable, worker.__file__, str(config)], cwd=self.root,
                             env=dict(os.environ, COMMITVERDICT_ROLE="executor"), capture_output=True, timeout=30)
        self.assertEqual((run.returncode, run.stdout, run.stderr), (NO_MATCH, b"", b""))
        self.assertEqual((self.root/"a.txt").read_text(), "old")

    def test_demo_exact_mode_is_local_opt_in(self):
        from unittest.mock import patch
        from commitverdict.controller import demo
        control = self.root/"control"
        local_model = {"model": {"url": "http://127.0.0.1:1/v1", "id": "m"}}
        cloud_model = {"model": {"url": "https://example.invalid/v1", "id": "m"}, "allow_external_transfer": True}

        def prepare(name, local=None, cloud=None):
            paths = []
            for label, data in (("local", local), ("cloud", cloud)):
                path = None
                if data is not None:
                    path = self.root/f"{name}-{label}.json"
                    path.write_text(json.dumps(data))
                paths.append(path)
            return demo.prepare(control, name, *paths)

        def route_config(name, label):
            return json.loads((control/"fixtures"/name/f"{label}.json").read_text())

        with patch.object(demo.shutil, "which", lambda tool: "/opt/bin/" + tool), patch.object(demo.subprocess, "run"):
            prepare("exact", dict(local_model, edit_mode="exact_replace"))
            self.assertEqual(route_config("exact", "local")["edit_mode"], "exact_replace")
            prepare("legacy", local_model)
            self.assertNotIn("edit_mode", route_config("legacy", "local"))
            prepare("mixed", dict(local_model, edit_mode="exact_replace"), cloud_model)
            self.assertEqual(route_config("mixed", "local")["edit_mode"], "exact_replace")
            self.assertNotIn("edit_mode", route_config("mixed", "cloud"))
            prepare("anchor", dict(local_model, edit_mode="exact_replace", edit_anchor="a - b"))
            self.assertEqual(route_config("anchor", "local")["edit_anchor"], "a - b")
            private = {"model": {"url": "http://10.0.0.1:1/v1", "id": "m"}}
            for name, local, cloud, message in (
                    ("cloud-anchor", local_model, dict(cloud_model, edit_anchor="x"), "local-only"),
                    ("private-anchor", dict(private, edit_mode="exact_replace", edit_anchor="x"), None, "loopback"),
                    ("modeless-anchor", dict(local_model, edit_anchor="x"), None, "exact replacement"),
                    ("empty-anchor", dict(local_model, edit_mode="exact_replace", edit_anchor=""), None, "edit_anchor"),
                    ("cloud", None, dict(cloud_model, edit_mode="exact_replace"), "local-only"),
                    ("both", local_model, dict(cloud_model, edit_mode="exact_replace"), "local-only"),
                    ("unknown", dict(local_model, edit_mode="fuzzy"), None, "edit mode"),
                    ("null", dict(local_model, edit_mode=None), None, "edit mode")):
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, message):
                    prepare(name, local, cloud)
                self.assertFalse((control/"fixtures"/name).exists())
                self.assertFalse((control/"jobs"/f"{name}.json").exists())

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
                self.assertEqual(state["model"]["provider"], "commitverdict")
                self.assertEqual(state["effectivePermissionPreset"], "read-only")
                self.assertIsInstance(rpc.cancel(), dict)
                result = rpc.resume()
                self.assertFalse(result["turnStarted"])
                self.assertFalse(result["resumed"])
