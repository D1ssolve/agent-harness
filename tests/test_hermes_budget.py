import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from commitverdict.omo import chat_bridge
from commitverdict.omo.hermes_budget import HermesBudget, HermesBudgetStop
from test_omo_chat import FAKE


class HermesBudgetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.profile, self.omo = root / "profile", root / "omo"
        self.profile.mkdir()
        agent = self.omo / ".omo" / "agent"
        agent.mkdir(parents=True)
        (agent / "settings.json").write_text(json.dumps({"defaultProvider": "fixture", "defaultModel": "chat"}))
        (self.omo / "case").write_text("ok")
        exe = root / "omobin"
        exe.write_text("#!" + sys.executable + "\n" + FAKE)
        exe.chmod(0o700)
        e = patch.dict(os.environ, HERMES_HOME=str(self.profile), COMMITVERDICT_OMO_HOME=str(self.omo),
                       COMMITVERDICT_OMO_BIN=str(exe), COMMITVERDICT_HERMES_TOKEN_BUDGET="7")
        e.start()
        self.addCleanup(e.stop)

    def call(self):
        return chat_bridge.complete([{"role": "user", "content": "Synthetic budget fixture."}])

    def prompts(self):
        t = self.omo / "trace"
        return [row for line in t.read_text().splitlines() if (row := json.loads(line)).get("type") == "prompt"] if t.exists() else []

    def test_first_rpc_sent_at_limit_next_never_sent(self):
        self.assertEqual(self.call()["usage"]["total_tokens"], 7)
        with self.assertRaisesRegex(HermesBudgetStop, "^hermes_budget_exhausted$"):
            self.call()
        self.assertEqual(len(self.prompts()), 1)
        self.assertEqual(HermesBudget.configured().path.stat().st_mode & 0o777, 0o600)

    def test_zero_and_bad_configuration_never_send(self):
        for value, failure in (("0", "hermes_budget_exhausted"), ("-1", "hermes_budget_invalid_configuration")):
            with patch.dict(os.environ, COMMITVERDICT_HERMES_TOKEN_BUDGET=value):
                with self.assertRaisesRegex(HermesBudgetStop, failure):
                    self.call()
        self.assertEqual(self.prompts(), [])

    def test_unknown_and_pending_hold_across_instances(self):
        first = HermesBudget.configured()
        first.admit()
        with self.assertRaisesRegex(HermesBudgetStop, "hermes_budget_usage_unknown"):
            self.call()
        first.settle(None)
        with self.assertRaisesRegex(HermesBudgetStop, "hermes_budget_usage_unknown"):
            self.call()
        self.assertEqual(self.prompts(), [])

    def test_disabled_does_not_create_meter(self):
        os.environ.pop("COMMITVERDICT_HERMES_TOKEN_BUDGET")
        self.assertEqual(self.call()["usage"]["total_tokens"], 7)
        self.assertEqual(self.call()["usage"]["total_tokens"], 7)
        self.assertEqual(len(self.prompts()), 2)
        self.assertEqual(list(self.profile.iterdir()), [])

    def test_launcher_usage_defaults_on_and_honors_opt_out(self):
        from commitverdict.setup_hermes import environment
        with patch.dict(os.environ):
            os.environ.pop("COMMITVERDICT_HERMES_USAGE", None)
            self.assertEqual(environment()["COMMITVERDICT_HERMES_USAGE"], "1")
            os.environ["COMMITVERDICT_HERMES_USAGE"] = "0"
            self.assertEqual(environment()["COMMITVERDICT_HERMES_USAGE"], "0")

    def test_launcher_propagates_only_explicit_meter_controls(self):
        from commitverdict.setup_hermes import environment
        with patch.dict(os.environ, COMMITVERDICT_HERMES_USAGE="1", COMMITVERDICT_UNRELATED_SECRET="sensitive"):
            env = environment()
        self.assertEqual(env["COMMITVERDICT_HERMES_USAGE"], "1")
        self.assertEqual(env["COMMITVERDICT_HERMES_TOKEN_BUDGET"], "7")
        self.assertNotIn("COMMITVERDICT_UNRELATED_SECRET", env)

    def controlled_run(self, review_limit=None, limit_override=None):
        from commitverdict.controller.loop import run
        from commitverdict.server import policy as parse_policy
        repo = self.profile.parent / "source"
        repo.mkdir()
        for args in (("init","-q"), ("add","."), ("commit","-qm","base")):
            if args[0] == "add":
                (repo / "solution.txt").write_text("before")
            subprocess.run(["git","-c","core.hooksPath=/dev/null","-c","user.name=Fixture","-c",
                            "user.email=fixture@example.invalid",*args],cwd=repo,check=True,capture_output=True)
        def command(body):
            return [sys.executable, "-I", "-c", body]
        budget = HermesBudget.configured()
        policy = parse_policy({
            "routes": [{"name":"trusted-model-fixture","argv":command(
                "import os; from pathlib import Path; Path('solution.txt').write_text('after');"
                """Path(os.environ['COMMITVERDICT_METRICS_FILE']).write_text('{"tokens":{"total":7}}')""")}],
            "gates": [{"name":"real-check","argv":command(
                "from pathlib import Path; assert Path('solution.txt').read_text() == 'after'")}],
            "reviewer": {"name":"review","argv":command("raise SystemExit(101)")},
            "allowed_paths":["solution.txt"],"max_attempts":1,"step_seconds":8,"total_seconds":25,
            "max_tokens_by_role": {} if review_limit is None else {"review":review_limit},
            "shared_hermes_budget":{"path":str(budget.path), "limit":budget.limit if limit_override is None else limit_override},
        })
        state=run(repo,self.profile.parent/"control-state",policy)
        self.assertEqual((repo/"solution.txt").read_text(),"before")
        receipt=state["verification_receipt"]
        self.assertNotIn(str(budget.path),json.dumps(receipt))
        self.assertIsNone(receipt["accepted_sha"])
        return receipt

    def test_Hermes_spend_blocks_controller_executor_before_dispatch(self):
        self.assertEqual(self.call()["usage"]["total_tokens"],7)
        receipt=self.controlled_run()
        self.assertEqual(receipt["reason"],"hermes_budget_exhausted")
        self.assertEqual(receipt["shared_hermes_token_limit"],7)
        self.assertEqual(receipt["metering_by_role"]["executor"]["dispatches"],0)
        self.assertEqual(len(self.prompts()),1)

    def test_controller_spend_blocks_review_and_next_Hermes_dispatch(self):
        receipt=self.controlled_run()
        self.assertEqual(receipt["reason"],"hermes_budget_exhausted")
        self.assertEqual(receipt["metering_by_role"]["executor"]["usage"]["total"],7)
        self.assertEqual(receipt["metering_by_role"]["review"]["dispatches"],0)
        self.assertEqual([c["result"] for c in receipt["attempts"][0]["checks"]],["pass","not_run"])
        with self.assertRaisesRegex(HermesBudgetStop,"hermes_budget_exhausted"):
            self.call()
        self.assertEqual(self.prompts(),[])

    def test_mismatched_shared_threshold_fails_closed(self):
        self.call()
        r=self.controlled_run(limit_override=20)
        self.assertEqual(r["reason"],"hermes_budget_limit_mismatch")
        self.assertEqual(r["metering_by_role"]["executor"]["dispatches"],0)
