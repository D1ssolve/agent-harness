import importlib.util
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from commitverdict.omo import dialogue


path = Path(__file__).resolve().parents[1] / "integrations/hermes/plugins/omo-sessions/__init__.py"
spec = importlib.util.spec_from_file_location("commitverdict_session_commands", path)
commands = importlib.util.module_from_spec(spec)
spec.loader.exec_module(commands)


class Ctx:
    def __init__(self):
        self.hooks, self.commands, self.tools = {}, {}, {}

    def register_tool(self, **kwargs):
        self.tools[kwargs['name']] = kwargs

    def register_hook(self, name, callback):
        self.hooks[name] = callback

    def register_command(self, name, handler, *args, **kwargs):
        self.commands[name] = handler


def registered(enabled):
    ctx = Ctx()
    with patch.dict(os.environ, {"COMMITVERDICT_HERMES_USAGE": "1" if enabled else "0"}):
        commands.register(ctx)
    return ctx


def section(text, role):
    lines = text.splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith(commands.ROLES[role] + ":"))
    numbers = lambda l: [int(n) for n in re.findall(r"\d+", l)]
    return numbers(lines[start]), {l.split(":")[0].strip(): numbers(l) for l in lines[start+1:start+4]}



class SkillSearchTests(unittest.TestCase):
    def test_rank_metadata_and_limit(self):
        rows = [("run-tests", "Run existing dotnet tests with filters"),
                ("optimizing-ef-core-queries", "Diagnose slow EF Core queries and N+1 generated SQL"),
                ("code-testing-agent", "Generate unit tests for code coverage")]
        found = commands.rank_skill_metadata("EF Core slow queries N+1", rows, 1)
        self.assertEqual([r["name"] for r in found], ["optimizing-ef-core-queries"])
        self.assertEqual(commands.rank_skill_metadata("unmatched-xyz", rows), [])
        self.assertIsInstance(commands.rank_skill_metadata('"; DROP TABLE skills; --', rows), list)
        for query, limit in [("", 5), ("x" * 513, 5), ("SQL", 0), ("SQL", True), ("SQL", 9)]:
            with self.subTest(query=query[:15], limit=limit), self.assertRaises(ValueError):
                commands.rank_skill_metadata(query, rows, limit)

    def test_native_catalog_resolution_and_description_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "skills"
            root.mkdir()
            public = root / "public"
            public.mkdir()
            file = public / "SKILL.md"
            file.write_text("---\nname: public\ndescription: unique search phrase\n---\nprivate-body")
            outside = Path(tmp) / "outside"
            outside.mkdir()
            escape = outside / "SKILL.md"
            escape.write_text("---\nname: outside\ndescription: leak\n---\nsecret")
            rows = [
                {"load_name": "public", "path": file, "root": root, "description": "clipped"},
                {"load_name": None, "path": file, "root": root},
                {"load_name": "outside", "path": escape, "root": root},
            ]
            fake_tools = SimpleNamespace(_skill_catalog=lambda: rows)
            fake_utils = SimpleNamespace(parse_frontmatter=lambda text: (
                {"description": text.split("description: ", 1)[1].splitlines()[0]}, "ignored"))
            with patch.dict(sys.modules, {"tools.skills_tool": fake_tools, "agent.skill_utils": fake_utils}):
                metadata = commands.skill_metadata()
                self.assertEqual(metadata, [("public", "unique search phrase")])
                result = commands.handle_skill_search({"query": "unique"})
                self.assertIn("public", result)
                self.assertNotIn("private-body", result)
                self.assertNotIn("outside", result)

    def test_tool_registered_in_existing_skills_toolset(self):
        ctx = registered(enabled=False)
        tool = ctx.tools["skill_search"]
        self.assertEqual(tool["toolset"], "skills")
        self.assertIs(tool["handler"], commands.handle_skill_search)
        self.assertEqual(tool["schema"]["parameters"]["additionalProperties"], False)

    def test_fts_unavailable_falls_back(self):
        with patch.object(commands, "skill_metadata", return_value=[]), \
                patch.object(commands.sqlite3, "connect", side_effect=commands.sqlite3.OperationalError("private path")):
            result = commands.handle_skill_search({"query": "find skill"})
            self.assertIn("skills_list", result)
            self.assertNotIn("private path", result)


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

    def test_usage_disabled_registers_no_hooks_and_touches_no_ledger(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(sys.modules, hermes_constants=SimpleNamespace(get_hermes_home=lambda: tmp)):
            ctx = registered(enabled=False)
            self.assertEqual(ctx.hooks, {})
            self.assertIn("COMMITVERDICT_HERMES_USAGE=1", ctx.commands["omo_usage"]("", session_id="s", platform="cli"))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_usage_hooks_dedupe_attempts_and_keep_roles_separate(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(sys.modules, hermes_constants=SimpleNamespace(get_hermes_home=lambda: tmp)):
            home = Path(tmp)
            home.chmod(0o755)
            ctx = registered(enabled=True)
            hook, usage = ctx.hooks, ctx.commands["omo_usage"]
            self.assertIn("post_tool_call", hook)
            ledger = home/"omo-sessions"/"usage.sqlite3"
            usage("", session_id="s", platform="cli")
            self.assertFalse(ledger.exists())
            raw = dict(provider="secret-provider", model="secret-model", messages=[{"content":"secret prompt"}],
                       response="secret reply", api_key="sk-secret", error="secret error")
            # Direct request: post before pre, repeated pre, repeated post without usage keeps measured values.
            hook["post_api_request"](api_request_id="req-direct-1", usage=dict(prompt_tokens=100, output_tokens=20,
                                     total_tokens=120, cache_read_tokens=80, reasoning_tokens=5), **raw)
            hook["pre_api_request"](api_request_id="req-direct-1", **raw)
            hook["pre_api_request"](api_request_id="req-direct-1", **raw)
            hook["post_api_request"](api_request_id="req-direct-1", usage=None)
            hook["pre_api_request"](api_request_id="req-direct-2")  # stream or failure without post
            hook["post_api_request"](api_request_id="", usage=dict(prompt_tokens=7))
            hook["post_api_request"](api_request_id=42, usage=dict(prompt_tokens=7))
            # Auxiliary retries in a turn are distinct attempts; zero is measured, invalid values are unknown.
            for retry, counts in ((0, dict(prompt_tokens=0, output_tokens=0, total_tokens=0)),
                                  (1, dict(prompt_tokens=True, output_tokens=4, total_tokens="9"))):
                for _ in range(2):
                    hook["pre_auxiliary_call"](api_request_id="aux-1", retry_count=retry, turn_id="turn-1", **raw)
                    hook["post_auxiliary_call"](api_request_id="aux-1", retry_count=retry, turn_id="turn-1",
                                                usage=counts, **raw)
            # Turnless auxiliary post-only, reusing a direct ID, stays separate; oversize/negative are unknown.
            hook["post_auxiliary_call"](api_request_id="req-direct-1", retry_count=0, turn_id=None,
                                        usage=dict(prompt_tokens=10**13, output_tokens=3, total_tokens=13))
            hook["post_auxiliary_call"](api_request_id="aux-2", retry_count=0, turn_id="", usage=dict(prompt_tokens=-1))
            hook["post_auxiliary_call"](api_request_id="aux-3", retry_count=False, usage=dict(prompt_tokens=1))
            hook["post_auxiliary_call"](api_request_id="aux-4", usage=dict(prompt_tokens=1))

            text = usage("", session_id="s", platform="cli")
            head, fields = section(text, "direct")
            self.assertEqual(head, [2, 2, 1, 0])
            self.assertEqual(fields, dict(prompt_tokens=[100, 1, 2], output_tokens=[20, 1, 2], total_tokens=[120, 1, 2]))
            head, fields = section(text, "aux_turn")
            self.assertEqual(head, [2, 2, 2, 0])
            self.assertEqual(fields, dict(prompt_tokens=[0, 1, 2], output_tokens=[4, 2, 2], total_tokens=[0, 1, 2]))
            head, fields = section(text, "aux_background")
            self.assertEqual(head, [2, 0, 2, 2])
            self.assertEqual(fields, dict(prompt_tokens=[0, 2], output_tokens=[3, 1, 2], total_tokens=[13, 1, 2]))

            self.assertEqual(home.stat().st_mode & 0o777, 0o755)
            self.assertEqual(ledger.stat().st_mode & 0o777, 0o600)
            stored = b"".join(p.read_bytes() for p in ledger.parent.iterdir() if p.is_file())
            for secret in (b"secret", b"sk-", b"req-direct", b"aux-1", b"turn-1", b"cache", b"reasoning"):
                self.assertNotIn(secret, stored)
                self.assertNotIn(secret.decode(), text)
            self.assertIn("доступен", usage("", session_id="s", platform="telegram"))

    def test_usage_hooks_fail_open_without_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp)/"home-is-a-file"
            blocker.write_text("")
            with patch.dict(sys.modules, hermes_constants=SimpleNamespace(get_hermes_home=lambda: blocker)):
                ctx = registered(enabled=True)
                self.assertIsNone(ctx.hooks["post_api_request"](api_request_id="r", usage=dict(prompt_tokens=1)))
                self.assertNotIn(str(blocker), ctx.commands["omo_usage"]("", session_id="s", platform="cli"))
