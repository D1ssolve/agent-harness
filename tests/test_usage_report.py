import importlib.util
from hashlib import sha256
import json
import subprocess
import sys
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

from commitverdict.controller.loop import Gate, Policy, Route, run
from commitverdict.evaluation.usage_report import build_report

ROOT = Path(__file__).resolve().parents[1]


class UsageReportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def cli(self, *args):
        return subprocess.run([sys.executable, "-m", "commitverdict.evaluation", "usage-report", *map(str, args)],
                              cwd=ROOT, capture_output=True, text=True, timeout=15)

    def test_real_controller_limit_and_plugin_ledger_in_the_cli(self):
        repo = self.root / "source"
        repo.mkdir()
        def git(*args):
            subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                            "-c", "core.hooksPath=/dev/null", *args], cwd=repo, check=True, capture_output=True)
        git("init", "-q")
        (repo / "value").write_text("0")
        git("add", "value")
        git("commit", "-qm", "fixture")
        def step(code):
            return (sys.executable, "-I", "-c", code)
        writer = Route("write", step("import os;from pathlib import Path;"
            "Path('value').write_text('1');"
            """Path(os.environ['COMMITVERDICT_METRICS_FILE']).write_text('{"tokens":{"input":5,"output":0,"total":5}}')"""))
        reviewer = Gate("review", step("raise SystemExit(99)"))
        statefile = self.root / "run"
        basic = Gate("basic", step("from pathlib import Path;assert Path('value').read_text()=='1'"))
        result = run(repo, statefile, Policy((writer,), (basic,), reviewer, ("value",),
                                             max_tokens_by_role={"review": 0}))
        self.assertEqual(result["reason"], "token_budget/review")
        spec = importlib.util.spec_from_file_location("hermes_meter_fixture",
            ROOT / "integrations/hermes/plugins/omo-sessions/__init__.py")
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
        source = statefile / "state.json"
        ledger = self.root / "ledger/usage.sqlite3"
        fields = dict(api_request_id="private-transaction-id", messages="private prompt")
        measured = dict(fields, usage=dict(prompt_tokens=0, output_tokens=0, total_tokens=0))
        plugin.record(ledger, "direct", False, dict(api_request_id="without-post"))
        plugin.record(ledger, "direct", True, measured)
        plugin.record(ledger, "direct", True, measured)
        plugin.record(ledger, "aux", True, dict(measured, retry_count=0, turn_id=None))
        plugin.record(ledger, "aux", True, dict(fields, retry_count=1, turn_id=None,
                                               usage=dict(total_tokens=4)))
        plugin.record(ledger, "aux", True, dict(fields, retry_count=2, turn_id="private-turn"))
        before = (source.read_bytes(), ledger.read_bytes())
        proc = self.cli("--receipt", source, "--hermes-ledger", ledger)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["controller"]["budget_stop"], "token_budget/review")
        executor = report["controller"]["roles"]["executor"]
        self.assertEqual(executor["tokens"]["output_tokens"], dict(status="complete", measured=1, total=0))
        self.assertIsNone(executor["reported_cost_usd"]["total"])
        review = report["controller"]["roles"]["review"]
        self.assertEqual(review["next_dispatch_token_limit"], 0)
        self.assertEqual(review["tokens"]["total_tokens"]["status"], "not_observed")
        h = report["hermes"]
        self.assertFalse(h["budgets_enforced_by_report"])
        self.assertEqual(h["roles"]["direct"]["tokens"]["total_tokens"],
                         dict(status="partial", measured=1, total=None, known_subtotal=0))
        self.assertEqual(h["roles"]["aux_background"]["tokens"]["total_tokens"],
                         dict(status="complete", measured=2, total=4))
        self.assertEqual(h["roles"]["aux_turn"]["tokens"]["total_tokens"]["status"], "unknown")
        self.assertIsNone(report["cross_source_total"])
        self.assertNotIn("private", proc.stdout)
        self.assertEqual(before, (source.read_bytes(), ledger.read_bytes()))
        self.assertEqual((repo / "value").read_text(), "0")

    def test_partial_and_malformed_usage_does_not_invent_totals(self):
        path = self.root / "receipt.json"
        path.write_text(json.dumps(dict(version=1, decision="exhausted", reason="token_unknown/executor",
            max_tokens_by_role=dict(executor=10, review=True),
            metering_by_role={"executor": dict(dispatches=3, token_reports=dict(total=2, output=3, input=5),
                                              usage=dict(total=7, input=9, output=False),
                                              cost_reports=1, cost=2)})))
        report = build_report(receipt=path)
        self.assertEqual(report["controller"]["budget_stop"], "token_unknown/executor")
        item = report["controller"]["roles"]["executor"]
        for metric in item["tokens"].values():
            self.assertIsNone(metric["total"])
        self.assertEqual(item["tokens"]["total_tokens"]["status"], "partial")
        self.assertEqual(item["tokens"]["prompt_tokens"]["status"], "unknown")
        self.assertIsNone(item["reported_cost_usd"]["total"])
        self.assertIsNone(report["controller"]["roles"]["review"]["next_dispatch_token_limit"])
        self.assertEqual(report["hermes"]["status"], "not_provided")

    def test_attempt_events_and_explicit_operator_observations_at_cli(self):
        repo = self.root / "source"
        repo.mkdir()
        def git(*args):
            subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                            "-c", "core.hooksPath=/dev/null", *args], cwd=repo, check=True, capture_output=True)
        git("init", "-q")
        (repo / "value").write_text("0")
        git("add", "value")
        git("commit", "-qm", "fixture")
        def step(code):
            return (sys.executable, "-I", "-c", code)
        first = Route("fixture_private_route", step("import os;from pathlib import Path;"
            "Path('value').write_text('1');"
            """Path(os.environ['COMMITVERDICT_METRICS_FILE']).write_text('{"tokens":{"input":7,"total":7},"cost":0.25}')"""))
        second = Route("second_private_route", step("from pathlib import Path; Path('value').write_text('2')"))
        gate = Gate("check", step("from pathlib import Path; assert Path('value').read_text()=='2'"))
        reviewer = Gate("review", step("import os;from pathlib import Path;"
            """Path(os.environ['COMMITVERDICT_METRICS_FILE']).write_text('{"tokens":{"total":0},"cost":0}')"""))
        folder = self.root / "run"
        run(repo, folder, Policy((first, second), (gate,), reviewer, ("value",), max_attempts=2))
        state = folder / "state.json"
        source = state.read_bytes()
        state_value = json.loads(source)
        self.assertEqual(state_value["status"], "accepted")
        def invoke(filename, *args):
            return subprocess.run([sys.executable, "-m", "commitverdict", "evaluate", "usage-report", "--receipt",
                                   str(filename), *map(str, args)], cwd=ROOT, capture_output=True, text=True, timeout=15)
        def observed(proc):
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("private_route", proc.stdout)
            return json.loads(proc.stdout)["controller"]["attempt_metering"]
        result = observed(invoke(state))
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["operator_interventions"], {"status": "not_recorded", "total": None})
        bad, good = result["attempts"]
        self.assertEqual(bad["roles"]["executor"]["reported_cost_usd"], dict(status="complete", measured=1, total=.25))
        self.assertEqual(bad["roles"]["executor"]["tokens"]["total_tokens"]["total"], 7)
        self.assertEqual(bad["roles"]["review"]["reported_cost_usd"]["status"], "not_observed")
        self.assertEqual(good["roles"]["executor"]["tokens"]["total_tokens"], dict(status="unknown", measured=0, total=None))
        self.assertEqual(good["roles"]["review"]["reported_cost_usd"], dict(status="complete", measured=1, total=0))
        self.assertEqual(good["roles"]["review"]["tokens"]["total_tokens"]["total"], 0)
        receipt = self.root / "receipt.json"
        receipt.write_text(json.dumps(state_value["verification_receipt"]))
        self.assertEqual(observed(invoke(receipt))["status"], "receipt_only_need_controller_state")
        operator = self.root / "operator.json"
        observations = {"version": 1, "state_sha256": sha256(source).hexdigest(),
                        "attempts": [{"attempt": 1, "count": 0}]}
        operator.write_text(json.dumps(observations))
        before = operator.read_bytes()
        result = observed(invoke(state, "--operator-observations", operator))
        self.assertEqual(result["operator_interventions"],
                         dict(status="partial", measured=1, total=None, known_subtotal=0, source="operator_observations"))
        self.assertEqual([r["operator_interventions"] for r in result["attempts"]],
                         [{"status": "reported", "total": 0}, {"status": "unknown", "total": None}])
        self.assertEqual(before, operator.read_bytes())
        observations["attempts"].append({"attempt": 2, "count": 1})
        operator.write_text(json.dumps(observations))
        self.assertEqual(observed(invoke(state, "--operator-observations", operator))["operator_interventions"],
                         dict(status="complete", measured=2, total=1, source="operator_observations"))
        for changed in ({**observations, "state_sha256": "0" * 64},
                        {**observations, "attempts": [{"attempt": 1, "count": 0}] * 2},
                        {**observations, "attempts": [{"attempt": 3, "count": 1}]},
                        {**observations, "attempts": [{"attempt": 1, "count": True}]},
                        {**observations, "attempts": [{"attempt": 1, "count": 1, "note": "SENSITIVE"}]},
                        {**observations, "metadata": "SENSITIVE"}):
            operator.write_text(json.dumps(changed))
            proc = invoke(state, "--operator-observations", operator)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertNotIn("SENSITIVE", proc.stdout + proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["controller"]["attempt_metering"]["operator_interventions"],
                             {"status": "unavailable", "total": None})
        operator.write_text(json.dumps(observations).replace('"version": 1', '"version": 1, "version": 1'))
        self.assertEqual(invoke(state, "--operator-observations", operator).returncode, 1)
        operator.write_text(json.dumps(observations))
        self.assertEqual(invoke(receipt, "--operator-observations", operator).returncode, 1)
        symlink = self.root / "operator-link.json"
        symlink.symlink_to(operator)
        self.assertEqual(invoke(state, "--operator-observations", symlink).returncode, 1)
        self.assertEqual(state.read_bytes(), source)
        # Unpaired/duplicated result events must not invent attribution.
        corrupt = self.root / "corrupt-state.json"
        duplicate = next(e for e in state_value["events"] if e["stage"] == "executor_result")
        state_value["events"].append(duplicate)
        corrupt.write_text(json.dumps(state_value))
        invalid = build_report(receipt=corrupt)["controller"]["attempt_metering"]
        self.assertEqual((invalid["status"], invalid["attempts"]), ("unavailable", None))

    def test_incomplete_dispatch_is_unknown_not_zero(self):
        path = self.root / "state.json"
        zero = {"dispatches": 0, "cost_reports": 0, "token_reports": dict(input=0, output=0, total=0),
                "usage": None, "cost": None}
        receipt = {"version": 2, "decision": "exhausted", "attempts": [{"attempt": 1}],
                   "metering_by_role": {"executor": {**zero, "dispatches": 1}, "review": zero}}
        path.write_text(json.dumps({"verification_receipt": receipt,
                                   "events": [{"attempt": 1, "stage": "executor", "name": "execution"}]}))
        result = build_report(receipt=path)["controller"]["attempt_metering"]
        self.assertEqual(result["status"], "available")
        executor = result["attempts"][0]["roles"]["executor"]
        self.assertEqual((executor["observed_dispatches"], executor["results_seen"]), (1, 0))
        self.assertEqual(executor["reported_cost_usd"], dict(status="unknown", measured=0, total=None))
        self.assertEqual(executor["tokens"]["total_tokens"], dict(status="unknown", measured=0, total=None))

    def test_attempt_costs_keep_controller_addition_order(self):
        costs = [.1, .2, .3]
        aggregate = 0
        events = []
        for n, cost in enumerate(costs, 1):
            aggregate += cost
            events.extend([{"attempt": n, "stage": "executor", "name": "execution"},
                           {"attempt": n, "stage": "executor_result", "name": "execution", "metrics": {"cost": cost}}])
        zero = {"dispatches": 0, "cost_reports": 0, "token_reports": dict(input=0, output=0, total=0),
                "usage": None, "cost": None}
        path = self.root / "state.json"
        receipt = {"version": 2, "attempts": [{"attempt": n} for n in range(1, 4)],
                   "metering_by_role": {"executor": {**zero, "dispatches": 3, "cost_reports": 3, "cost": aggregate},
                                        "review": zero}}
        path.write_text(json.dumps({"verification_receipt": receipt, "events": events}))
        result = build_report(receipt=path)["controller"]["attempt_metering"]
        self.assertEqual(result["status"], "available")
        self.assertEqual([r["roles"]["executor"]["reported_cost_usd"]["total"] for r in result["attempts"]], costs)

    def test_legacy_unavailable_and_bad_ledger(self):
        receipt = self.root / "receipt"
        ledger = self.root / "database"
        receipt.write_text('{"version": 1,"decision":"accepted"}')
        ledger.write_text("private corrupt sqlite")
        proc = self.cli("--receipt", receipt, "--hermes-ledger", ledger)
        self.assertEqual(proc.returncode, 1)
        report = json.loads(proc.stdout)
        self.assertEqual(report["controller"]["status"], "legacy_no_role_metering")
        self.assertEqual(report["hermes"]["status"], "unavailable")
        self.assertNotIn("private", proc.stdout + proc.stderr)
        self.assertFalse((self.root / "missing").exists())
        self.assertEqual(self.cli("--receipt", self.root / "missing").returncode, 1)
        receipt.write_text('{"version":true}')
        self.assertEqual(self.cli("--receipt", receipt).returncode, 1)
        self.assertEqual(self.cli().returncode, 2)

    def test_hermes_launch_attribution_leaves_shared_turns_unallocated(self):
        spec = importlib.util.spec_from_file_location("hermes_cause_fixture",
            ROOT / "integrations/hermes/plugins/omo-sessions/__init__.py")
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
        ledger = self.root / "ledger/usage.sqlite3"
        task_a, task_b, task_c = (str(uuid.uuid4()) for _ in range(3))

        def event(turn, api, session="private-session", **fields):
            return dict(session_id=session, turn_id=turn, api_request_id=api, **fields)

        def launch(turn, api, tool, run, **overrides):
            observer = event(turn, api, tool_call_id=tool,
                             tool_name="mcp__engineering__omo_engineer", status="ok",
                             result=json.dumps({"result": json.dumps({"run_id": run, "status":"running"})}))
            observer.update(overrides)
            plugin.record_launch(ledger, observer)

        def observe(turn, api, tokens, **fields):
            plugin.record(ledger, "direct", True,
                          event(turn, api, usage={"total_tokens": tokens}, **fields))

        # One main request and two deliveries of the same response count only once.
        observe("t-one", "api-solo", 13)
        launch("t-one", "api-solo", "call-one", task_a)
        launch("t-one", "api-solo", "call-one", task_a)
        observe("t-one", "api-later", 99)  # Same turn, but not the request that called the launch.
        # A late second launch makes the earlier allocation of this entire turn unsafe.
        observe("t-shared", "api-shared", 29)
        launch("t-shared", "api-shared", "call-two", task_a)
        launch("t-shared", "api-shared", "call-same-request", task_b)
        observe("t-shared", "api-third", 31)
        launch("t-shared", "api-third", "call-three", task_b)
        # A launch with no post metric remains unknown; errors and similar-named tools do not bind.
        launch("t-no-metric", "api-no-metric", "call-four", task_c)
        launch("t-ignored", "api-later", "call-five", task_b, status="error")
        launch("t-ignored", "api-later", "call-six", task_b, tool_name="mcp__other__omo_engineer")
        launch("t-ignored", "api-later", "call-seven", task_b, result={"result":{"run_id":"invalid"}})
        plugin.record(ledger, "aux", True, dict(api_request_id="private-background", retry_count=0,
                                              usage={"total_tokens": 111}))
        before=ledger.read_bytes()
        self.assertFalse(any(s.encode() in before for s in
            (task_a,task_b,task_c,"t-shared","private-session","api-solo","call-one")))

        def report(run):
            p=self.cli("--hermes-ledger",ledger,"--run-id",run)
            self.assertEqual(p.returncode,0,p.stderr)
            self.assertNotIn(run,p.stdout)
            out=json.loads(p.stdout)
            self.assertIsNone(out["cross_source_total"])
            return out["hermes_launch_attribution"], out["hermes"]

        a, h=report(task_a)
        self.assertEqual(a["observed_unshared_requests"],1)
        self.assertEqual(a["unallocated_turns"],1)
        self.assertEqual(a["tokens"]["total_tokens"]["total"],13)
        self.assertFalse(a["is_total_run_cost"])
        self.assertEqual(h["roles"]["aux_background"]["tokens"]["total_tokens"]["total"],111)
        b, _=report(task_b)
        self.assertEqual((b["observed_unshared_requests"],b["unallocated_turns"]),(0,1))
        self.assertIsNone(b["tokens"]["total_tokens"]["total"])
        c, _=report(task_c)
        self.assertEqual(c["tokens"]["total_tokens"]["status"],"unknown")
        self.assertEqual(ledger.read_bytes(),before)
        self.assertEqual(self.cli("--hermes-ledger",ledger,"--run-id","not-a-run").returncode,2)

    def test_hermes_review_origin_keeps_fork_spend_out_of_foreground_and_launch(self):
        spec = importlib.util.spec_from_file_location("hermes_review_fixture",
            ROOT / "integrations/hermes/plugins/omo-sessions/__init__.py")
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
        params = {"origin":"background_review"}
        provenance = SimpleNamespace(get_current_write_origin=lambda: params["origin"])
        hooks = {}
        ctx = SimpleNamespace(register_hook=lambda k,f:hooks.update({k:f}), register_command=lambda *a,**kw:None,
                              register_tool=lambda **kw:None)
        home = self.root
        run_id = str(uuid.uuid4())
        ids = dict(session_id="h",turn_id="review-turn",api_request_id="review-request")
        with patch.dict(sys.modules,{"tools.skill_provenance":provenance,
                "hermes_constants":SimpleNamespace(get_hermes_home=lambda: str(home))}), \
             patch.dict("os.environ",{"COMMITVERDICT_HERMES_USAGE":"1"}):
            plugin.register(ctx)
            hooks["pre_api_request"](**ids)
            hooks["post_api_request"](**ids,usage={"total_tokens":27})
            hooks["post_tool_call"](**ids,tool_call_id="tool",tool_name="mcp__engineering__job_start",
                                    status="ok",result={"result":{"run_id":run_id}})
            params["origin"]="refine_review"
            hooks["post_auxiliary_call"](session_id="h",turn_id="refine-turn",api_request_id="refine-aux",
                                         retry_count=0,usage={"total_tokens":3})
            params["origin"]="assistant_tool"
            hooks["post_api_request"](**ids,usage={"total_tokens":27}) # duplicate with no review context
            hooks["pre_api_request"](session_id="h",turn_id="foreground",api_request_id="fg-unknown")
        out=build_report(hermes_ledger=home/"omo-sessions/usage.sqlite3",run_id=run_id)
        roles=out["hermes"]["roles"]
        self.assertEqual(roles["background_review"]["tokens"]["total_tokens"]["total"],30)
        self.assertIsNone(roles["direct"]["tokens"]["total_tokens"]["total"])
        self.assertEqual(out["hermes_launch_attribution"]["status"],"no_observed_launch")
