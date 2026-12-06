import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from harness.omo import chat_bridge
from harness.omo.hermes_budget import HermesBudget, HermesBudgetStop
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
        e = patch.dict(os.environ, HERMES_HOME=str(self.profile), HARNESS_OMO_HOME=str(self.omo),
                       HARNESS_OMO_BIN=str(exe), HARNESS_HERMES_TOKEN_BUDGET="7")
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
            with patch.dict(os.environ, HARNESS_HERMES_TOKEN_BUDGET=value):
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
        os.environ.pop("HARNESS_HERMES_TOKEN_BUDGET")
        self.assertEqual(self.call()["usage"]["total_tokens"], 7)
        self.assertEqual(self.call()["usage"]["total_tokens"], 7)
        self.assertEqual(len(self.prompts()), 2)
        self.assertEqual(list(self.profile.iterdir()), [])

    def test_launcher_propagates_only_explicit_meter_controls(self):
        from harness.setup_hermes import environment
        with patch.dict(os.environ, HARNESS_HERMES_USAGE="1", HARNESS_UNRELATED_SECRET="sensitive"):
            env = environment()
        self.assertEqual(env["HARNESS_HERMES_USAGE"], "1")
        self.assertEqual(env["HARNESS_HERMES_TOKEN_BUDGET"], "7")
        self.assertNotIn("HARNESS_UNRELATED_SECRET", env)
