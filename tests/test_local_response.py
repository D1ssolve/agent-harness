import contextlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from commitverdict.controller import local_response as lr, worker


class LocalResponseTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            "local_response_profile": "inkling_schema", "edit_mode": "exact_replace",
            "edit_anchor": "old", "task": "sample", "file": "a.txt",
            "model": {"url": "http://127.0.0.1:17632/v1", "id": "Inkling-2-Mini"},
        }
        self.obs = {"prompt_tokens": 12, "completion_tokens": 9, "total_tokens": 21}

    def served(self, content='{"new":"new"}', finish="stop", status=200, data=None):
        conn = Mock()
        response = conn.getresponse.return_value
        response.status = status
        value = {"usage": self.obs, "choices": [{"finish_reason": finish,
                 "message": {"content": content, "reasoning_content": "not for logs"}}]}
        response.read.return_value = json.dumps(value if data is None else data).encode()
        return conn

    def test_loopback_only_and_execution_only(self):
        for url in ("http://192.168.1.5:9/v1", "http://localhost:9/v1",
                    "https://127.0.0.1:9/v1", "http://me@127.0.0.1:9/v1",
                    "http://127.0.0.1:9/v1?proxy=x", "http://127.0.0.1:9/v1#test",
                    "http://127.0.0.1:9/other", "http://127.0.0.1/v1"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                lr.endpoint({**self.config, "model": {"url": url, "id": "yes"}}, review=False)
        for key, value in (("timeout", 26), ("timeout", True), ("timeout", float("nan")),
                           ("allow_external_transfer", True), ("edit_mode", None)):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                lr.endpoint({**self.config, key: value}, review=False)
        with self.assertRaises(ValueError):
            lr.endpoint(self.config, review=True)

    def test_exact_write_single_post_and_sanitized_usage(self):
        conn = self.served()
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            Path("a.txt").write_text("before old after")
            Path("metrics").touch()
            with patch.dict(os.environ, COMMITVERDICT_ROLE="executor", COMMITVERDICT_METRICS_FILE="metrics"), \
                    patch.object(lr.http.client, "HTTPConnection", return_value=conn) as rpc:
                self.assertEqual(worker.perform(self.config), 0)
            self.assertEqual(Path("a.txt").read_text(), "before new after")
            self.assertEqual(json.loads(Path("metrics").read_bytes()),
                             {"tokens": {"input": 12, "output": 9, "total": 21}, "cost": None})
        rpc.assert_called_once_with("127.0.0.1", 17632, timeout=25)
        conn.request.assert_called_once()
        self.assertEqual(conn.request.call_args.args, ("POST", "/v1/chat/completions"))
        request = json.loads(conn.request.call_args.kwargs["body"])
        self.assertEqual(request["reasoning_effort"], "none")
        self.assertTrue(request["response_format"]["json_schema"]["strict"])
        self.assertEqual(request["max_tokens"], 4096)
        self.assertNotIn("tools", request)
        self.assertNotIn("Authorization", conn.request.call_args.kwargs["headers"])
        conn.close.assert_called_once_with()

    def test_distinct_failures_leave_file_unchanged(self):
        cases = [
            (self.served(content=None), lr.NO_CONTENT),
            (self.served(content='{"new":"partial"}', finish="length"), lr.INCOMPLETE),
            (self.served(data={"choices": []}), lr.PROTOCOL),
            (self.served(status=302), lr.SERVICE),
            (self.served(content='{"new":"first","new":"second"}'), worker.BAD_JSON),
            (self.served(content='```json\n{"new":"fenced"}\n```'), worker.BAD_JSON),
        ]
        timeout = self.served()
        timeout.getresponse.side_effect = TimeoutError()
        cases.append((timeout, lr.TIME_LIMIT))
        large = self.served()
        large.getresponse.return_value.read.return_value = b" " * (lr.MAX_BODY + 1)
        cases.append((large, lr.PROTOCOL))
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory), \
                patch.dict(os.environ, COMMITVERDICT_ROLE="executor", COMMITVERDICT_METRICS_FILE="metrics"):
            Path("route.json").write_text(json.dumps(self.config))
            for conn, code in cases:
                with self.subTest(code=code), patch.object(lr.http.client, "HTTPConnection", return_value=conn):
                    Path("a.txt").write_text("old")
                    self.assertEqual(worker.main("route.json"), code)
                    self.assertEqual(Path("a.txt").read_text(), "old")
                    conn.request.assert_called_once()
                    conn.close.assert_called_once()

    def test_only_allowlisted_metrics_and_no_retry_on_missing_content(self):
        conn = self.served(data={"choices": [{"finish_reason": "stop",
                           "message": {"reasoning_content": "private scratchpad"}}],
                           "usage": {"prompt_tokens": 12, "completion_tokens": True, "total_tokens": -1}})
        observed = {}
        with patch.object(lr.http.client, "HTTPConnection", return_value=conn), \
                self.assertRaises(lr.LocalResponseError) as err:
            lr.complete(self.config["model"], lr.endpoint(self.config, review=False), "brief", observed)
        self.assertEqual(err.exception.code, lr.NO_CONTENT)
        self.assertEqual(observed, {"input": 12})
        conn.request.assert_called_once()
