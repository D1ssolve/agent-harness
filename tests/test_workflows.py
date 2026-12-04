from pathlib import Path
import tempfile
import unittest

from harness.omo import workflows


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
