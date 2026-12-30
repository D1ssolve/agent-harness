import concurrent.futures
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from commitverdict import server
from commitverdict.omo import dialogue, workflows
import test_server


# This stdio peer rejects a follow-up unless the same process handled the human answer.
PLAN_FAKE = r'''
import json, os, sys
from pathlib import Path

home = Path(os.environ["HOME"])
case = (home / "case").read_text()
skill = {"name":"skill:ulw-plan", "syntax":"dollar", "source":"skill", "filePath":"/fixture/SKILL.md",
         "sourceInfo":{"source":"extension:omo","scope":"system"}}
answered = False

def emit(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)), flush=True)

def trace(data):
    with (home / "trace").open("a") as log:
        log.write(json.dumps(data) + "\n")

def settle():
    emit("agent_end")
    emit("agent_settled")
    emit("agent_idle")

trace({"argv":sys.argv[1:]})
for line in sys.stdin:
    cmd = json.loads(line)
    trace(cmd)
    name = cmd["type"]
    data = {}
    if name == "get_protocol_info":
        data = {"mode":"classic","protocolVersion":1,"capabilities":["ui_answer_ledger"]}
    elif name == "get_state":
        data = {"sessionId":"native-fixture", "effectivePermissionPreset":"auto","permissionPresetStatus":"applied",
                "model":{"provider":"fixture","id":"chat"}}
    elif name == "get_commands":
        data = {"commands":[skill]}
    elif name == "prompt":
        emit("agent_start")
        if cmd["message"].startswith("$ulw-plan "):
            emit("skill_invocation",skills=[{"name":"ulw-plan","path":skill["filePath"]}])
            emit("extension_ui_request",method="question",id="native-dialog-1",waitForAnswer=True,
                 questions=[{"id":"compat","header":"API","question":"Keep compatibility?",
                             "options":[{"label":"Yes"},{"label":"No"}]}])
        elif case == "dialog":
            emit("extension_ui_request",method="confirm",id="permission",title="SENSITIVE")
        else:
            if cmd["message"].startswith("User follow-up"):
                assert answered
                Path("input").write_text("new")
            settle()
    elif name == "extension_ui_response":
        assert cmd["uiRequestId"] == "native-dialog-1"
        assert cmd["answers"] == {"compat":{"selected":["Yes"]}}
        assert cmd["comment"] == "Keep the old API"
        answered = True
        emit("question_resolved",id="native-dialog-1",outcome="answered")
        settle()
    elif name == "get_last_assistant_text":
        data = {"text":"READY"}
    emit("response", command=name, id=cmd["id"], success=True, data=data)
'''


class DialogueTests(unittest.TestCase):
    def setUp(self):
        test_server.MCPTests.setUp(self)
        self.spec.update(allow_native_engineering=True, native_workflow_tools={"ulw-plan":["task","bash"]})
        (self.control / "jobs/test.json").write_text(json.dumps(self.spec))
        binary = self.root / "omo"
        binary.write_text("#!" + sys.executable + "\n" + PLAN_FAKE)
        binary.chmod(0o700)
        self.account = self.root / "account"
        settings = self.account / ".omo/agent/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"defaultProvider":"fixture","defaultModel":"chat"}))
        (self.account / "case").write_text("interactive")
        env = patch.dict(os.environ, COMMITVERDICT_OMO_HOME=str(self.account), COMMITVERDICT_OMO_BIN=str(binary))
        env.start()
        self.addCleanup(env.stop)

    def mcp(self, tool, **args):
        frames = [{"method":"initialize"}, {"method":"tools/call","params":{"name":tool, "arguments":args}}]
        script = "".join(json.dumps(dict(frame, jsonrpc="2.0", id=i))+"\n" for i,frame in enumerate(frames))
        out = subprocess.run([sys.executable,"-I",server.__file__,str(self.control)],input=script,text=True,
                             capture_output=True,check=True,timeout=8)
        result = json.loads(out.stdout.splitlines()[-1])["result"]
        if result.get("isError"):
            raise ValueError(result["content"][0]["text"])
        return json.loads(result["content"][0]["text"])

    def start(self, **extra):
        run = self.mcp("omo_engineer", project="test", request_id="card", task="Plan the API change",
                       intent="plan_first", **extra)
        self.assertEqual(run["workflow"], "ulw-plan")
        return run["run_id"]

    def test_native_answer_followup_and_acceptance_across_mcp_reconnections(self):
        run = self.start()
        def wait_slot(kind):
            state = self.mcp("omo_wait", run_id=run, timeout_seconds=5)
            self.assertEqual(state["status"], "running", state)
            slot, = state["pending"]
            self.assertEqual(slot["kind"], kind)
            return slot
        question = wait_slot("question")
        self.assertEqual(question["questions"][0]["question"], "Keep compatibility?")
        args = dict(run_id=run,question_id=question["id"],answer="Keep the old API",
                    answers={"compat":{"selected":["Yes"]}})
        with self.assertRaisesRegex(ValueError,"invalid_question_answer"):
            self.mcp("omo_answer", **dict(args, answers={"compat":{"selected":["Maybe"]}}))
        with self.assertRaisesRegex(ValueError,"unknown_dialogue_id"):
            self.mcp("omo_answer", **dict(args, question_id="0"*32))
        self.assertEqual(self.mcp("omo_answer", **args)["delivery"], "queued")
        first = wait_slot("idle")
        self.assertEqual(self.mcp("omo_answer", **args)["delivery"], "applied")
        with self.assertRaisesRegex(ValueError,"already_answered"):
            self.mcp("omo_answer", **dict(args, answer="Changed my mind"))
        follow = dict(run_id=run,turn_id=first["id"],message="Use this approach")
        self.mcp("omo_resume", **follow)
        second = wait_slot("idle")
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(question["native_session_id"], second["native_session_id"])
        self.assertEqual(self.mcp("omo_resume", **follow)["delivery"],"applied")
        self.mcp("omo_finish", run_id=run, turn_id=second["id"])
        state = self.mcp("omo_wait", run_id=run, timeout_seconds=5)
        self.assertEqual(state["status"], "accepted", state)
        self.assertEqual((Path(state["worktree"]) / "input").read_text(),"new")
        self.assertEqual((self.root / "source/input").read_text(),"base")
        trace = [json.loads(line) for line in (self.account / "trace").read_text().splitlines()]
        self.assertEqual(sum("argv" in r for r in trace),1)
        self.assertEqual(sum(r.get("type")=="prompt" for r in trace),2)
        self.assertEqual(sum(r.get("type")=="extension_ui_response" for r in trace),1)
        self.assertTrue(any("question" in r.get("capabilities",[]) for r in trace))

    def test_finish_still_requires_project_gates(self):
        run = self.mcp("omo_engineer",project="test",request_id="no-edits",task="Discuss",
                       intent="bounded_edit",keep_open=True)["run_id"]
        slot, = self.mcp("omo_wait",run_id=run,timeout_seconds=5)["pending"]
        self.mcp("omo_finish",run_id=run,turn_id=slot["id"])
        state = self.mcp("omo_wait",run_id=run,timeout_seconds=5)
        self.assertEqual((state["status"],state["commit"]),("exhausted",None))
        self.assertIn("empty_candidate",state["reason"])

    def test_unanswered_question_times_out(self):
        self.spec["step_seconds"] = 2
        (self.control / "jobs/test.json").write_text(json.dumps(self.spec))
        run = self.start()
        slot, = self.mcp("omo_wait",run_id=run,timeout_seconds=5)["pending"]
        state = test_server.MCPTests.wait(self,run)
        self.assertEqual((state["status"],state["commit"]),("exhausted",None))
        with self.assertRaisesRegex(ValueError,"dialogue_closed"):
            self.mcp("omo_answer",run_id=run,question_id=slot["id"],answer="Too late")

    @unittest.skipUnless(shutil.which("omo"), "OmO absent")
    def test_installed_native_question_capability_and_named_receipt(self):
        from commitverdict.omo.native import NativeError
        from commitverdict.omo.omo_chat import _AccountTurn
        agent = self.account / ".omo/agent"
        (agent / "models.json").write_text(json.dumps({"providers":{"fixture":{
            "baseUrl":"http://127.0.0.1:1/v1", "api":"openai-completions", "apiKey":"fixture",
            "models":[{"id":"chat"}]}}}))
        work = self.root / "empty"
        work.mkdir()
        # Explicit, local fixture in a temporary synthetic account. No provider prompt.
        extension = self.root / "fixture.ts"
        extension.write_text("""
import {writeFileSync} from "node:fs";
export default function (pi) {
  let turn = 0;
  pi.registerCommand("fixture-question", {
    description: "Test a blocking task question",
    handler: async (_, ctx) => {
      const number = ++turn;
      const result = await ctx.ui.question({requestId: "fixture-request-" + number, waitForAnswer: true,
        timeoutMs: 12000, questions: [{id: "compat", header: "API", question: "Keep compatibility?",
        options: [{label: "Yes"}, {label: "No"}], multiSelect: false}]});
      writeFileSync("received-" + number + ".json", JSON.stringify(result));
      ctx.ui.notify("fixture completed", "info");
    }
  });
}
""")
        wrapper = self.root / "omo-with-fixture"
        wrapper.write_text("#!/bin/sh\nexec " + shlex.join([shutil.which("omo"), "--extension", str(extension)]) + ' "$@"\n')
        wrapper.chmod(0o700)
        dialogue.initialize(self.root)
        def reply(action):
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                slots = dialogue.pending(self.root)
                if slots:
                    self.assertEqual(slots[0]["questions"][0]["id"], "compat")
                    dialogue.submit(self.root, slots[0]["id"], "question", action, True)
                    return slots[0]["id"]
                time.sleep(.05)
            self.fail("Native question missing")
        with patch.dict(os.environ, COMMITVERDICT_OMO_BIN=str(wrapper)), _AccountTurn(work,30,True,channel=self.root) as rpc:
            self.assertFalse(rpc.status()["isStreaming"])
            with self.assertRaisesRegex(NativeError, "rpc_rejected_extension_ui_response"):
                rpc.command("extension_ui_response", uiRequestId="missing",answerId="demo",answers={},comment="yes")
            commands = rpc.command("get_commands")["commands"]
            self.assertTrue(any(c["name"] == "fixture-question" for c in commands))
            rpc.dispatched = True
            session = rpc.status()["sessionId"]
            cases = [({"answers": {"compat":{"selected":["Yes"]}}}, "answered"),
                     ({"answer": "Сохрани прежний API"}, "comment-submitted")]
            for turn, (action, expected) in enumerate(cases, 1):
                file = work / f"received-{turn}.json"
                with concurrent.futures.ThreadPoolExecutor(1) as pool:
                    human = pool.submit(reply, action)
                    rpc.command("prompt", message="/fixture-question")
                    while not file.exists() or rpc.receipts:
                        rpc.frame()
                    slot = human.result()
                result = json.loads(file.read_text())
                self.assertEqual((result["status"], result["resolvedBy"]), (expected, "rpc_connection"))
                self.assertEqual(result["answers"], action.get("answers", {}))
                self.assertEqual(result.get("comment", ""), action.get("answer", ""))
                self.assertEqual(dialogue.submit(self.root, slot, "question", action, True), "applied")
                self.assertEqual(rpc.status()["sessionId"], session)

    def test_cancel_closes_question_and_preserves_base(self):
        run = self.start()
        slot, = self.mcp("omo_wait",run_id=run,timeout_seconds=5)["pending"]
        self.mcp("job_cancel", run_id=run)
        with self.assertRaisesRegex(ValueError, "dialogue_closed"):
            self.mcp("omo_answer",run_id=run,question_id=slot["id"],answer="Yes")
        state = test_server.MCPTests.wait(self, run)
        self.assertEqual(state["status"],"cancelled")
        self.assertIsNone(state["commit"])
        self.assertFalse(self.mcp("omo_wait",run_id=run)["pending"])

    def test_permission_dialog_is_never_offered(self):
        (self.account / "case").write_text("dialog")
        run = self.mcp("omo_engineer",project="test",request_id="permission",task="Edit",intent="bounded_edit")
        state = self.mcp("omo_wait",run_id=run["run_id"],timeout_seconds=5)
        self.assertEqual(state["pending"],[])
        self.assertEqual(state["reason"], "native_stop/operator_input_required")
        self.assertEqual(state["verification_receipt"]["attempts"][0]["executor"]["result"], "exit_32")
        self.assertNotIn("SENSITIVE", json.dumps(state))

    def test_deadline_and_concurrent_first_writer(self):
        dialogue.initialize(self.root)
        dialogue.offer(self.root,"expired","idle",{},time.time()-1)
        with self.assertRaisesRegex(ValueError,"closed"):
            dialogue.submit(self.root,"expired","idle",{"message":"late"}, True)
        dialogue.offer(self.root,"race","idle",{},time.time()+10)
        def race(i):
            try:
                return dialogue.submit(self.root,"race","idle",{"message":str(i)},True)
            except dialogue.DialogueError as exc:
                return str(exc)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(race, [1,2])), ["queued","dialogue_already_answered"])
        self.assertIn(dialogue.take(self.root,"race")["message"], {"1","2"})
        self.assertIsNone(dialogue.take(self.root,"race"))

    def test_routing(self):
        for intent, workflow in workflows.INTENTS.items():
            plan = "approved" if workflow == "ulw-execute" else None
            self.assertEqual(workflows.choose("auto",intent,plan),workflow)
        self.assertEqual(workflows.choose("direct","complex_implementation",None), "direct")
        with self.assertRaisesRegex(ValueError,"basename"):
            workflows.choose("auto","execute_plan",None)
        with self.assertRaisesRegex(ValueError,"unknown_workflow_intent"):
            workflows.choose("auto","sudo",None)
        with self.assertRaisesRegex(ValueError,"workflow_tools_not_configured"):
            self.mcp("omo_engineer",project="test",request_id="research",task="Investigate",intent="investigation")

    def test_auto_fallback_obeys_catalog_and_is_stable_on_retry(self):
        catalog = [dict(workflow=name, installed=True, enabled=name in ("direct","goal"))
                   for name in workflows.GUIDE]
        project = {"project":"test","task":"Fix in milestones","intent":"milestones","request_id":"route"}
        with patch.object(server,"workflow_catalog",return_value=catalog) as probe, patch.object(server,"launch"):
            recommendation = server.call(self.control,"omo_workflows",{"project":"test","intent":"milestones"})
            self.assertEqual(recommendation["recommendation"]["workflow"],"goal")
            first = server.call(self.control,"omo_engineer",project)
            self.assertEqual(first["workflow"],"goal")
            probe.reset_mock()
            self.assertEqual(server.call(self.control,"omo_engineer",project)["run_id"],first["run_id"])
            probe.assert_not_called()
            blocked = workflows.recommend(catalog,"plan_first")
            self.assertEqual((blocked["workflow"],blocked["available"]),("ulw-plan", False))
