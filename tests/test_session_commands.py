import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from harness.omo import dialogue


path = Path(__file__).resolve().parents[1] / "integrations/hermes/plugins/omo-sessions/__init__.py"
spec = importlib.util.spec_from_file_location("harness_session_commands", path)
commands = importlib.util.module_from_spec(spec)
spec.loader.exec_module(commands)


class SessionCommandTests(unittest.TestCase):
    def test_native_progress_excludes_waits_and_completed_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = {"status":"running", "events":[{"stage":"executor","time":150}]}
            dialogue.initialize(root)
            with patch("time.time", return_value=180):
                dialogue.record_event(root, "tool_execution_start", "read")
            with patch("time.time", return_value=361):
                data = dialogue.progress(root, state)
                self.assertEqual(data, dict(last_event_kind="tool_execution_start",last_event_tool="read",
                                            seconds_since_last_event=181,waiting=None,stalled=True))
                dialogue.offer(root, "q", "question", {"questions":[]}, 400)
                data = dialogue.progress(root, state)
                self.assertEqual((data["waiting"], data["stalled"]), ("question", False))
                self.assertFalse(dialogue.progress(root, dict(state, status="failed"))["stalled"])

    def test_commands_use_selected_run_and_pending_slot(self):
        calls = []
        ids = ["a"*8+"-1111-1111-1111-111111111111", "b"*8+"-1111-1111-1111-111111111111"]
        active = []
        def call(tool, args):
            calls.append((tool, args))
            if tool == "omo_sessions":
                found = [v for v in active if v["run_id"].startswith(args.get("prefix", ""))]
                return {"runs":found,"total":len(found),"page":1,"default_project":None}
            if tool == "omo_engineer":
                active.append(dict(run_id=ids[len(active)],status="running", workflow="direct"))
                return active[-1]
            row = next(v for v in active if v["run_id"] == args["run_id"])
            if tool == "omo_wait":
                return dict(row,pending=[{"kind":"idle","id":"expected-turn","text":"ready"}])
            if tool == "job_status":
                return row
            if tool == "job_cancel":
                row["status"] = "cancelled"
                return row
            return {"delivery":"queued"}
        with tempfile.TemporaryDirectory() as tmp:
            selected = Path(tmp)/"chat"
            def cmd(raw, name="omo"):
                return commands.handle(call, selected, name, raw)
            for run in ids:
                self.assertIn(run,cmd("--project demo Do something","omo_new"))
            self.assertIn(ids[0],cmd("list"))
            self.assertIn("ready",cmd("resume 1"))
            self.assertIn("queued",cmd("resume aaaaaaaa next step"))
            self.assertEqual(calls[-1],("omo_resume",dict(run_id=ids[0],turn_id="expected-turn",message="next step")))
            self.assertIn("queued",cmd("finish"))
            cmd("", "omo_new")
            self.assertEqual(calls[-1],("job_cancel",{"run_id":ids[0]}))
            self.assertEqual(active[1]["status"],"running")
            self.assertEqual(selected.read_text(),"")
            with self.assertRaises(ValueError):
                cmd("resume ../outside")
