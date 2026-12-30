from pathlib import Path
import tempfile
import unittest

from commitverdict.omo import workflows


class WorkflowPolicyTests(unittest.TestCase):
    def test_operator_owns_delegation_and_eval(self):
        with self.assertRaisesRegex(ValueError, "not_configured"):
            workflows.tools_for({}, "ulw-loop")
        self.assertIn("update_goal", workflows.tools_for({}, "goal"))
        tools = workflows.tools_for({"native_workflow_tools": {"ulw-loop": ["eval", "task"]}}, "ulw-loop")
        self.assertIn("eval", tools)

    def test_execute_uses_only_existing_named_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp).resolve()
            with self.assertRaisesRegex(ValueError, "missing"):
                workflows.invocation("ulw-execute", "", "demo", cwd)
            plans = cwd / ".omo/plans"
            plans.mkdir(parents=True)
            (plans / "demo.md").write_text("A synthetic plan")
            self.assertEqual(workflows.invocation("ulw-execute", "--ship", "demo", cwd), "$ulw-execute demo")
            for plan in ("../demo", "demo --ship", "/tmp/private", None):
                with self.assertRaises(ValueError):
                    workflows.invocation("ulw-execute", "", plan, cwd)

    def test_rejects_shadowed_provider_and_escapes_inline_skill(self):
        row = {"name":"skill:ultrawork", "syntax":"dollar", "source":"skill",
               "sourceInfo":{"source":"extension:omo", "scope":"system"}}
        self.assertIsNotNone(workflows.command_row([row], "ultrawork"))
        self.assertIsNone(workflows.command_row([row, row], "ultrawork"))
        self.assertIsNone(workflows.command_row([dict(row, sourceInfo={"scope":"project"})], "ultrawork"))
        self.assertNotIn("$skill:", workflows.invocation("goal", '{"task":"print $skill:demo"}', None, Path.cwd()))

    def test_risk_rules_narrow_workflows_by_enforced_scope(self):
        profile = {"allowed_paths": ["docs.md", "logic.py", "schema.sql"], "workflow_risk": {"rules": [
            {"paths": ["logic.py"], "workflows": ["ultrawork", "ulw-loop"]},
            {"paths": ["schema.sql"], "workflows": ["ulw-loop"]}]}}
        self.assertIsNone(workflows.risk_allowed({}, ["logic.py"]))
        self.assertIsNone(workflows.risk_allowed(profile, ["docs.md"]))
        self.assertEqual(workflows.risk_allowed(profile, ["docs.md", "logic.py"]), ["ultrawork", "ulw-loop"])
        self.assertEqual(workflows.risk_allowed(profile, ["logic.py", "schema.sql"]), ["ulw-loop"])
        rule = {"paths": ["logic.py"], "workflows": ["ultrawork"]}
        for policy in ([rule], {"rules": "logic.py"}, {"rules": [dict(rule, workflows=["yolo"])]},
                       {"rules": [dict(rule, workflows=[["ultrawork"]])]}, {"rules": [dict(rule, paths=[])]},
                       {"rules": [dict(rule, paths="logic.py")]}, {"rules": [dict(rule, paths=[1])]},
                       {"default": []}, {"rules": [rule], "risk": "low"}, {"rules": [dict(rule, risk="low")]}):
            with self.subTest(policy=policy), self.assertRaisesRegex(ValueError, "invalid_workflow_risk_policy"):
                workflows.risk_allowed(dict(profile, workflow_risk=policy), ["logic.py"])
        # A misspelled watched path would never match; it is rejected whatever the task scope.
        for scope in (["docs.md"], ["logic.py"]):
            with self.subTest(scope=scope), self.assertRaisesRegex(ValueError, "risk_rule_path_outside_profile"):
                workflows.risk_allowed(dict(profile, workflow_risk={"rules": [dict(rule, paths=["logic.yp"])]}), scope)
        with self.assertRaisesRegex(ValueError, "risk_policy_allows_no_workflow"):
            workflows.risk_allowed(dict(profile, workflow_risk={"default": ["direct"], "rules": [rule]}), ["logic.py"])

    def test_selection_escalates_within_policy_and_never_downgrades(self):
        def catalog(*missing):
            return [dict(workflow=mode, use="", installed=True, enabled=mode not in missing)
                    for mode in workflows.GUIDE]
        allowed = ["ultrawork", "ulw-loop"]
        escalated = workflows.recommend(catalog(), "bounded_edit", allowed)
        self.assertEqual((escalated["workflow"], escalated["preferred"], escalated["available"]),
                         ("ultrawork", "direct", True))
        self.assertEqual(workflows.recommend(catalog(), "milestones", allowed)["workflow"], "ulw-loop")
        refused = workflows.recommend(catalog("ulw-loop"), "milestones", allowed)
        self.assertEqual((refused["workflow"], refused["available"]), ("ulw-loop", False))
        self.assertEqual(workflows.recommend(catalog("ulw-loop"), "milestones")["workflow"], "goal")
        self.assertFalse(workflows.recommend(catalog("ultrawork", "ulw-loop"), "bounded_edit", allowed)["available"])
