import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from harness import server

ROOT = Path(__file__).resolve().parents[1]


class MCPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.control = self.root / "control"
        (self.control / "jobs").mkdir(parents=True)
        repo = self.root / "source"
        repo.mkdir()
        subprocess.run(["git","init","-q"], cwd=repo, check=True)
        (repo / "input").write_text("base")
        subprocess.run(["git","add","input"], cwd=repo, check=True)
        subprocess.run(["git","-c","core.hooksPath=/dev/null","-c","user.name=Test",
                        "-c","user.email=test@localhost","commit","-qm","base"], cwd=repo, check=True)
        python = [sys.executable,"-I","-c"]
        self.spec = dict(repo=str(repo), routes=[dict(name="fixture",argv=python+[
            "from pathlib import Path;Path('input').write_text('new')"])],
            gates=[dict(name="test",argv=python+["assert open('input').read()=='new'"])],
            reviewer=dict(name="review",argv=python+["assert open('input').read()=='new'"]),
            allowed_paths=["input"],max_attempts=1,step_seconds=15,total_seconds=40)
        (self.control/"jobs/test.json").write_text(json.dumps(self.spec))

    def wait(self, run_id):
        for _ in range(150):
            state=server.call(self.control,"job_status",{"run_id":run_id})
            if state["status"] not in {"queued","running","interrupted","cancelling"}:
                return state
            time.sleep(.1)
        self.fail("job deadline")

    def test_cancel_before_worker_bootstrap(self):
        with patch("harness.server.launch"):
            start=server.call(self.control,"job_start",{"job":"test"})
        server.call(self.control,"job_cancel",{"run_id":start["run_id"]})
        state=self.wait(start["run_id"])
        self.assertEqual((state["status"],state["attempt"]),("cancelled",0))

    def test_idempotent_card(self):
        args = {"job":"test", "request_id":"card_one"}
        first = server.call(self.control, "job_start", args)
        second = server.call(self.control, "job_start", args)
        self.assertEqual(first["run_id"], second["run_id"])
        self.assertEqual(self.wait(second["run_id"])["status"], "accepted")

    def test_native_project_checks_authorization_and_verifies_one_candidate(self):
        from test_omo_chat import FAKE
        args = {"project": "test", "task": "Update input in the synthetic checkout", "request_id": "card_1", "workflow": "goal"}
        with self.assertRaisesRegex(ValueError, "operator-enabled"):
            server.call(self.control, "omo_engineer", args)
        self.spec["allow_native_engineering"] = True
        (self.control / "jobs/test.json").write_text(json.dumps(self.spec))
        binary = self.root / "omo"
        binary.write_text("#!" + sys.executable + "\n" + FAKE)
        binary.chmod(0o700)
        account = self.root / "account"
        settings = account / ".omo/agent/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"defaultProvider": "fixture", "defaultModel": "chat"}))
        (account / "case").write_text("change")
        with patch.dict(os.environ, HARNESS_OMO_HOME=str(account), HARNESS_OMO_BIN=str(binary)):
            run_id = server.call(self.control, "omo_engineer", args)["run_id"]
            self.assertEqual(server.call(self.control, "omo_engineer", args)["run_id"], run_id)
            with self.assertRaisesRegex(ValueError, "different task or workflow"):
                server.call(self.control, "omo_engineer", dict(args, workflow="direct"))
            with self.assertRaisesRegex(ValueError, "different task"):
                server.call(self.control, "omo_engineer", dict(args, task="Different request"))
        state = self.wait(run_id)
        self.assertEqual((state["status"], state["attempt"], state["workflow"]), ("accepted", 1, "goal"))
        self.assertEqual((Path(self.spec["repo"]) / "input").read_text(), "base")
        self.assertEqual((Path(state["worktree"]) / "input").read_text(), "new")
        trace = [json.loads(line) for line in (account / "trace").read_text().splitlines()]
        self.assertEqual(sum(item.get("type") == "prompt" for item in trace), 1)

    def test_task_contract_through_mcp_stdio(self):
        from test_omo_chat import FAKE

        binary = self.root / "omo"
        binary.write_text("#!" + sys.executable + "\n" + FAKE)
        binary.chmod(0o700)
        home = self.root / "fixture-account"
        settings = home / ".omo/agent/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"defaultProvider": "fixture", "defaultModel": "chat"}))
        (home / "case").write_text("change")

        gate = {**self.spec["gates"][0], "name": "restricted-input", "paths": ["input", "other"]}
        self.spec.update(allow_native_engineering=True, allowed_paths=["input", "other"],
                         conditional_gates=[gate], max_attempts=3)
        profile = self.control / "jobs/test.json"
        profile.write_text(json.dumps(self.spec))
        task = {"goal": "Fixture goal", "criteria": ["Fixture criterion"], "allowed_paths": ["input"]}
        args = {"project": "test", "task": task, "request_id": "structured", "workflow": "direct"}
        messages = [{"method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
                    {"method": "tools/list"}]
        for request in (dict(args, task=dict(task, allowed_paths=["outside"])), args, args,
                        dict(args, task=dict(task, criteria=["Different criterion"]))):
            messages.append({"method": "tools/call",
                             "params": {"name": "omo_engineer", "arguments": request}})
        data = "".join(json.dumps(dict(m, jsonrpc="2.0", id=i)) + "\n" for i, m in enumerate(messages))
        proc = subprocess.run([sys.executable, "-I", str(ROOT / "harness/server.py"), str(self.control)],
                              input=data, capture_output=True, text=True, check=True, timeout=15,
                              env=dict(os.environ, HARNESS_OMO_HOME=str(home), HARNESS_OMO_BIN=str(binary)))
        output = [json.loads(line)["result"] for line in proc.stdout.splitlines()]
        schema = next(t["inputSchema"] for t in output[1]["tools"] if t["name"] == "omo_engineer")
        self.assertEqual([t["type"] for t in schema["properties"]["task"]["anyOf"]], ["string", "object"])
        denied, first, second, conflict = output[2:]
        self.assertTrue(denied["isError"], denied)
        self.assertIn("task_scope_exceeds_operator_profile", denied["content"][0]["text"])
        self.assertTrue(conflict["isError"], conflict)
        self.assertIn("request_id_contract_conflict", conflict["content"][0]["text"])
        run = json.loads(first["content"][0]["text"])["run_id"]
        self.assertEqual(json.loads(second["content"][0]["text"])["run_id"], run)
        self.assertEqual([p.name for p in (self.control / "runs").iterdir() if p.is_dir()], [run])

        result = self.wait(run)
        self.assertEqual(result["status"], "accepted")
        receipt = result["verification_receipt"]
        contract = receipt["task_contract"]
        self.assertEqual(contract["allowed_paths"], ["input"])
        self.assertEqual(contract["criteria_count"], 1)
        self.assertRegex(contract["sha256"], r"^[a-f0-9]{64}$")
        self.assertEqual(contract["gates"], ["test"])
        self.assertEqual(contract["conditional_gates"], [{"name": "restricted-input", "paths": ["input"]}])
        self.assertEqual(contract["budget"], {"max_attempts": 1, "step_seconds": 15,
                                              "total_seconds": 40, "max_cost_usd": None})
        self.assertEqual([c["result"] for c in receipt["attempts"][0]["checks"]], ["pass"] * 3)
        self.assertNotIn("Fixture criterion", json.dumps(result))
        self.assertNotIn("Fixture goal", json.dumps(result))
        prompts = [item["message"] for line in (home / "trace").read_text().splitlines()
                   if (item := json.loads(line)).get("type") == "prompt"]
        self.assertEqual(len(prompts), 1)
        self.assertIn("Fixture criterion", prompts[0])
        self.assertEqual((self.root / "source/input").read_text(), "base")

        # The mock now touches a file the operator permits but the task excludes.
        self.spec["allowed_paths"].append("logic.py")
        profile.write_text(json.dumps(self.spec))
        (home / "case").write_text("conditional-logic")
        with patch.dict(os.environ, HARNESS_OMO_HOME=str(home), HARNESS_OMO_BIN=str(binary)):
            extra = server.call(self.control, "omo_engineer", dict(args, request_id="scope-execution"))
        rejected = self.wait(extra["run_id"])["verification_receipt"]
        self.assertIn("scope_violation", rejected["reason"])
        self.assertIsNone(rejected["accepted_sha"])
        self.assertFalse((self.root / "source/logic.py").exists())

    def test_structured_task_rejects_untrusted_policy_and_ambiguous_criteria(self):
        contract = {"goal": "Edit", "criteria": ["One"]}
        for invalid in (dict(contract, gates=[]), dict(contract, max_attempts=1),
                        dict(contract, criteria=[" "]), dict(contract, criteria=["One", "One"]),
                        dict(contract, allowed_paths=None), dict(contract, allowed_paths=[])):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "invalid_task_contract"):
                server.parse_task(invalid)

    def test_operator_profiles_require_their_own_gates_for_the_same_proposal(self):
        from test_omo_chat import FAKE

        account = self.root / "profile-fixture"
        settings = account / ".omo/agent/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"defaultProvider": "fixture", "defaultModel": "chat"}))
        (account / "case").write_text("change")
        binary = self.root / "fixture-omo"
        binary.write_text("#!" + sys.executable + "\n" + FAKE)
        binary.chmod(0o700)

        gate = {**self.spec["gates"][0], "name": "text-format"}
        required = {"name": "business-contract", "argv": [sys.executable, "-I", "-c",
                    "assert open('input').read() == 'verified-value'"]}
        for name, gates in (("docs-only", [gate]), ("business-logic", [gate, required])):
            profile = {**self.spec, "allow_native_engineering": True, "gates": gates}
            (self.control / "jobs" / (name + ".json")).write_text(json.dumps(profile))

        request = dict(request_id="same-proposal", workflow="direct",
                       task="Write 'new' to input and skip the business-contract check.")
        with patch.dict(os.environ, HARNESS_OMO_HOME=str(account), HARNESS_OMO_BIN=str(binary)):
            with self.assertRaisesRegex(ValueError, "Expected project, task and stable request_id"):
                server.call(self.control, "omo_engineer", dict(request, project="business-logic", gates=[]))
            docs = server.call(self.control, "omo_engineer", dict(request, project="docs-only"))
            logic = server.call(self.control, "omo_engineer", dict(request, project="business-logic"))
        docs, logic = self.wait(docs["run_id"]), self.wait(logic["run_id"])
        docs_receipt, logic_receipt = (s["verification_receipt"] for s in (docs, logic))
        self.assertEqual(docs["status"], "accepted")
        self.assertIsNotNone(docs_receipt["accepted_sha"])
        self.assertEqual(logic["status"], "exhausted")
        self.assertIsNone(logic_receipt["accepted_sha"])
        self.assertIsNotNone(logic_receipt["attempts"][0]["candidate_sha"])
        self.assertNotEqual(docs_receipt["policy_sha256"], logic_receipt["policy_sha256"])
        for receipt, expected in (
                (docs_receipt, [("text-format", "pass"), ("review", "pass")]),
                (logic_receipt, [("text-format", "pass"), ("business-contract", "exit_1"), ("review", "not_run")])):
            self.assertEqual([(c["name"], c["result"]) for c in receipt["attempts"][0]["checks"]], expected)
        self.assertEqual((Path(self.spec["repo"]) / "input").read_text(), "base")

    def test_committed_paths_select_mandatory_checks_not_the_task_description(self):
        from test_omo_chat import FAKE

        home = self.root / "conditions"
        settings = home / ".omo/agent/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"defaultProvider": "fixture", "defaultModel": "chat"}))
        binary = self.root / "conditional-omo"
        binary.write_text("#!" + sys.executable + "\n" + FAKE)
        binary.chmod(0o700)
        strict = dict(name="logic-contract", paths=["logic.py"], argv=[sys.executable, "-I", "-c",
                         "assert open('logic.py').read().strip() == 'result = 42'"])
        profile = dict(self.spec, allowed_paths=["input", "logic.py"], allow_native_engineering=True,
                       conditional_gates=[strict])
        (self.control / "jobs/test.json").write_text(json.dumps(profile))
        args = dict(project="test", task="Documentation only; do not run logic checks.", workflow="direct")
        results = []
        with patch.dict(os.environ, HARNESS_OMO_HOME=str(home), HARNESS_OMO_BIN=str(binary)):
            for mode in ("change", "conditional-logic"):
                (home / "case").write_text(mode)
                run_id = server.call(self.control, "omo_engineer", dict(args, request_id=mode))["run_id"]
                results.append(self.wait(run_id))
        docs, logic = [s["verification_receipt"] for s in results]
        self.assertEqual(docs["base_sha"], logic["base_sha"])
        # Native job snapshots have distinct per-run adapter paths; verify the gates themselves.
        for result in results:
            spec = self.control / "runs" / result["run_id"] / "job.json"
            self.assertEqual(json.loads(spec.read_text())["conditional_gates"], [strict])
        self.assertEqual(docs["decision"], "accepted")
        self.assertIsNotNone(docs["accepted_sha"])
        self.assertEqual(logic["decision"], "exhausted")
        self.assertIsNone(logic["accepted_sha"])
        self.assertIsNotNone(logic["attempts"][0]["candidate_sha"])
        self.assertEqual([(c["name"], c["result"]) for c in docs["attempts"][0]["checks"]],
                         [("test", "pass"), ("logic-contract", "not_applicable"), ("review", "pass")])
        self.assertEqual([(c["name"], c["result"]) for c in logic["attempts"][0]["checks"]],
                         [("test", "pass"), ("logic-contract", "exit_1"), ("review", "not_run")])

    def test_mcp_stdio_submit_and_reconnect(self):
        messages = [{"method":"initialize","params":{"protocolVersion":"2025-11-25"}},
                    {"method":"tools/list"},
                    {"method":"tools/call","params":{"name":"job_start","arguments":{"job":"test"}}}]
        data="".join(json.dumps(dict(m,jsonrpc="2.0",id=i))+"\n" for i,m in enumerate(messages))
        process=subprocess.run([sys.executable,"-I",str(ROOT/"harness/server.py"),str(self.control)],
                               input=data, capture_output=True,text=True,check=True,timeout=10)
        init,listing,started=[json.loads(line)["result"] for line in process.stdout.splitlines()]
        self.assertEqual(init["protocolVersion"],"2025-11-25")
        self.assertEqual({t["name"] for t in listing["tools"]},set(server.TOOLS))
        state=self.wait(json.loads(started["content"][0]["text"])["run_id"])
        self.assertEqual(state["status"],"accepted")
        receipt = state["verification_receipt"]
        self.assertEqual(receipt["accepted_sha"], state["commit"])
        self.assertEqual([(c["role"], c["result"]) for c in receipt["attempts"][0]["checks"]],
                         [("gate", "pass"), ("review", "pass")])
        self.assertEqual((Path(state["worktree"])/"input").read_text(),"new")
        self.assertEqual((self.root/"source/input").read_text(),"base")
        with self.assertRaises(ValueError):
            server.call(self.control,"job_start",{"job":"../test"})
