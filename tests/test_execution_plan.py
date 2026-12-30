import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from commitverdict import server, workspace


class ExecutionPlanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.control = self.root / "control"
        self.source = self.root / "source"
        self.source.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.source / "main.txt").write_text("base")
        self.git("add", "main.txt")
        self.git("commit", "-qm", "Fixture")
        self.worktree = self.root / "task"
        self.git("worktree", "add", "-qb", "task-branch", str(self.worktree))
        (self.worktree / "main.txt").write_text("uncommitted user change")
        self.selected = workspace.binding(self.worktree)

    def git(self, *args, root=None):
        return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null",
            "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-C", str(root or self.source), *args], timeout=10, text=True).strip()

    def plan(self, **args):
        return server.call(self.control, "omo_execution_plan", dict(args), selected=self.selected)

    def test_inspect_and_unqualified_write_do_not_use_an_ambient_worktree(self):
        workspace.authorize(self.control, self.selected)
        with patch.object(server, "start_job", side_effect=AssertionError("dispatch forbidden")):
            self.assertEqual(self.plan(operation="inspect")["mode"], "native_read_only")
            for operation in ("edit", "verify"):
                result = self.plan(operation=operation)
                self.assertEqual(result["mode"], "docker_disposable")
                self.assertEqual(result["reason"], "docker_runner_not_ready")
                self.assertTrue(result["preview_only"])
                self.assertFalse(result["host_fallback"])
                self.assertNotIn("branch", result)
        self.assertEqual((self.worktree / "main.txt").read_text(), "uncommitted user change")

    def test_selected_worktree_requires_explicit_and_current_authorization(self):
        self.assertEqual(self.plan(operation="edit", use_selected_worktree=True)["reason"],
                         "authorized_worktree_required")
        self.assertFalse(self.control.exists())
        workspace.authorize(self.control, self.selected)
        result = self.plan(operation="edit", use_selected_worktree=True)
        self.assertEqual((result["mode"], result["branch"], result["status"]),
                         ("docker_worktree", "task-branch", "blocked"))
        self.assertFalse((workspace.scope_dir(self.control, self.worktree) / "runs").exists())
        self.git("branch", "-m", "changed", root=self.worktree)
        with self.assertRaisesRegex(ValueError, "^worktree_changed$"):
            self.plan(operation="edit", use_selected_worktree=True)

    def test_no_arbitrary_path_or_string_coercion(self):
        for args in ({"operation": "run"}, {"operation": "edit", "use_selected_worktree": "true"},
                     {"operation": "edit", "path": str(self.worktree)}, {}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.plan(**args)

    def test_stdio_exposes_read_only_preview_without_dispatch(self):
        workspace.authorize(self.control, self.selected)
        packets = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "omo_execution_plan", "arguments": {"operation": "edit", "use_selected_worktree": True}}},
        ]
        ran = subprocess.run([sys.executable, "-B", str(Path(server.__file__).resolve()), str(self.control)],
                             input="".join(json.dumps(packet) + "\n" for packet in packets), cwd=self.worktree,
                             capture_output=True, text=True, timeout=10, check=True)
        responses = {row["id"]: row["result"] for row in map(json.loads, ran.stdout.splitlines())}
        tool = next(t for t in responses[2]["tools"] if t["name"] == "omo_execution_plan")
        self.assertTrue(tool["annotations"]["readOnlyHint"])
        self.assertEqual(tool["inputSchema"]["required"], ["operation"])
        self.assertEqual(json.loads(responses[3]["content"][0]["text"])["mode"], "docker_worktree")
        self.assertEqual(self.git("status", "--porcelain", root=self.source), "")
        self.assertEqual((self.worktree / "main.txt").read_text(), "uncommitted user change")
