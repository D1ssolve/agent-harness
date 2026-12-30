"""Registered Claude/OpenCode CLI fixtures. Never call a provider."""
import json, os, pathlib, subprocess, sys, tempfile, time, unittest
from commitverdict import server
from commitverdict.executors import profiles

class RegisteredExternal(unittest.TestCase):
    def exercise(self, kind, mode, local=False):
        with tempfile.TemporaryDirectory() as d:
            r=pathlib.Path(d).resolve(); repo=r/"repo"; repo.mkdir()
            def git(*a):
                return subprocess.check_output(["git","-c","core.hooksPath=/dev/null","-c","user.name=Test","-c","user.email=test@example.invalid",*a],cwd=repo,text=True)
            git("init","-q")
            (repo/"input").write_text("base"); (repo/"unrelated").write_text("keep")
            git("add","."); git("commit","-qm","base")
            base=git("rev-parse","HEAD")
            home=r/"profile"; home.mkdir(mode=0o700)
            if kind=="claude-cli" or local:
                key=home/"api-key"; key.write_text("synthetic-fixture"); key.chmod(0o600)
            fake=r/"cli"
            fake.write_text(f"""#!{sys.executable}
import json,os,pathlib,sys,time
a=sys.argv[1:]
kind={kind!r}; mode={mode!r}; local={local!r}; home=pathlib.Path({str(home)!r})
assert os.environ.get("OPENAI_API_KEY") is None
assert os.environ["HOME"]!=str(home)
assert 'Allowed write paths: ["input"]' in sys.stdin.read()
if kind=="claude-cli":
 assert "--bare" in a and "--no-session-persistence" in a and "--strict-mcp-config" in a
 assert a[a.index("--permission-mode")+1]=="dontAsk"
 assert a[a.index("--tools")+1]=="Read,Edit,Write,Glob,Grep"
 assert os.environ["ANTHROPIC_API_KEY"]=="synthetic-fixture"
 assert os.environ["CLAUDE_CONFIG_DIR"]!=str(home)
 success={{"type":"result","subtype":"success","is_error":False,"usage":{{"input_tokens":20,"output_tokens":3,"cache_read_input_tokens":7,"cache_creation_input_tokens":2}}}}
 error={{"type":"result","subtype":"success","is_error":True,"result":"private synthetic marker"}}
else:
 assert a[:2]==["--standalone","run"] and "--archived" in a and "--auto" not in a
 assert a[a.index("--agent")+1]=="commitverdict-bounded"
 assert os.environ["OPENCODE_DISABLE_PROJECT_CONFIG"]=="1"
 assert pathlib.Path(os.environ["XDG_DATA_HOME"])==home
 assert pathlib.Path(os.environ["XDG_CONFIG_HOME"])!=home
 cfg=json.loads((pathlib.Path(os.environ["XDG_CONFIG_HOME"])/"opencode"/"opencode.json").read_text())
 rules=cfg["permissions"]
 assert cfg["agents"]["commitverdict-bounded"]=={{"mode":"primary","permissions":rules}}
 assert rules[0]=={{"action":"*","resource":"*","effect":"deny"}}
 assert {{ "action":"edit","resource":"input","effect":"allow"}} in rules
 assert not any(x["effect"]=="allow" and x["action"] in ("shell","external_directory","subagent","skill","webfetch","*") for x in rules)
 assert os.environ.get("ANTHROPIC_API_KEY") is None
 if local:
  assert cfg["enabled_providers"]==["omlx"]
  assert cfg["model"]==cfg["small_model"]=="omlx/local-model"
  assert cfg["providers"]["omlx"]["settings"]["baseURL"]=="http://127.0.0.1:17632/v1"
  assert cfg["providers"]["omlx"]["settings"]["apiKey"]=="{{env:COMMITVERDICT_OMLX_API_KEY}}"
  assert os.environ["COMMITVERDICT_OMLX_API_KEY"]=="synthetic-fixture"
  assert "synthetic-fixture" not in json.dumps(cfg)
 else:
  assert "providers" not in cfg and "COMMITVERDICT_OMLX_API_KEY" not in os.environ
 success={{"type":"step_finish","part":{{"id":"step1","type":"step-finish","reason":"stop","tokens":{{"input":20,"output":3,"cache":{{"read":7,"write":2}},"total":32}}}}}}
 error={{"type":"error","error":{{"message":"private synthetic marker"}}}}
pathlib.Path("input").write_text("new")
if mode=="scope": pathlib.Path("unrelated").write_text("wrong")
if mode=="hang": time.sleep(30)
if mode=="error": print(json.dumps(error))
elif mode=="missing": print(json.dumps({{"type":"text","part":{{"text":"no terminal"}}}}))
else: print(json.dumps(success))
""")
            fake.chmod(0o700)
            control=r/"control"; (control/"jobs").mkdir(parents=True)
            spec={"kind":kind,"binary":str(fake),"home":str(home),"model":"fixture/model" if kind=="opencode-cli" else "fixture-model","task":"Update the fixture","allow_cloud_context":True}
            if local: spec.update(model="omlx/local-model",allow_cloud_context=False,local_endpoint="http://127.0.0.1:17632/v1",context_tokens=65536,output_tokens=4096)
            py=[sys.executable,"-I","-c"]
            job={"repo":str(repo),"executor":spec,"allowed_paths":["input"],"max_attempts":1,
                 "gates":[{"name":"behavior","argv":py+["assert open('input').read()=='new'"]}],
                 "reviewer":{"name":"review","argv":py+["assert open('unrelated').read()=='keep'"]},
                 "step_seconds":15,"total_seconds":45}
            self.assertIn(kind,profiles.ADAPTERS)
            (control/"jobs"/"fixture.json").write_text(json.dumps(job))
            ident=server.call(control,"job_start",{"job":"fixture","request_id":"one"})["run_id"]
            state=control/"runs"/ident/"run"/"state.json"
            if mode=="hang":
                for _ in range(200):
                    if state.exists() and any(e["stage"]=="executor" for e in json.loads(state.read_text())["events"]): break
                    time.sleep(.05)
                else: self.fail("executor did not start")
                server.call(control,"job_cancel",{"run_id":ident})
            for _ in range(300):
                s=server.call(control,"job_status",{"run_id":ident})
                if s["status"] not in ("queued","running","interrupted","cancelling"): break
                time.sleep(.05)
            else: self.fail("executor did not terminate")
            self.assertEqual(s["executor"],kind)
            self.assertEqual(git("rev-parse","HEAD"),base); self.assertFalse(git("status","--porcelain"))
            raw=state.read_text(); self.assertNotIn("private synthetic marker",raw)
            self.assertNotIn("synthetic-fixture",raw)
            if mode=="success":
                self.assertEqual(s["status"],"accepted",s)
                metrics=next(e["metrics"] for e in json.loads(raw)["events"] if e["stage"]=="executor_result")
                self.assertEqual(metrics["tokens"],{"input":29 if kind=="claude-cli" else 20,"output":3,"cacheRead":7,"cacheWrite":2,"total":32})
            elif mode=="hang": self.assertEqual(s["status"],"cancelled")
            else: self.assertNotEqual(s["status"],"accepted",s)

    def test_claude_registered(self):
        for mode in ("success","error","missing","scope","hang"):
            with self.subTest(mode=mode): self.exercise("claude-cli",mode)
    def test_opencode_registered(self):
        for mode in ("success","error","missing","scope","hang"):
            with self.subTest(mode=mode): self.exercise("opencode-cli",mode)

    def test_opencode_local_registered(self):
        self.exercise("opencode-cli","success",local=True)

class ProtocolTests(unittest.TestCase):
    def test_local_profile_rejects_non_loopback_and_cloud_routes(self):
        with tempfile.TemporaryDirectory() as d:
            home=pathlib.Path(d).resolve()
            profile={"kind":"opencode-cli","binary":sys.executable,"home":str(home),
                     "model":"omlx/local-model","task":"local","allow_cloud_context":False,
                     "local_endpoint":"http://127.0.0.1:17632/v1","context_tokens":65536,"output_tokens":4096}
            self.assertEqual(profiles.validate(profile),profile)
            for extra in ({"local_endpoint":"https://api.example.com/v1"},
                          {"local_endpoint":"http://127.0.0.1:17632/v1/../other"},
                          {"local_endpoint":"http://127.0.0.1:99999/v1"},
                          {"model":"openai/gpt"},{"kind":"codex-cli"},
                          {"allow_cloud_context":True},{"output_tokens":65536}):
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    profiles.validate({**profile,**extra})

    def test_opencode_aggregates_complete_steps_only(self):
        from commitverdict.executors.external_task import OpenCodeEvents
        def item(ident,reason,tokens):
            return json.dumps({"type":"step_finish","part":{"id":ident,"type":"step-finish","reason":reason,"tokens":tokens}}).encode()
        parser=OpenCodeEvents()
        parser.consume(item("a","tool-calls",{"input":3,"output":1,"total":4,"cache":{"read":0,"write":0}}))
        parser.consume(item("b","stop",{"input":7,"output":2,"cache":{"read":2,"write":0}}))
        self.assertEqual(parser.result(0),{"input":10,"output":3,"cacheRead":2,"cacheWrite":0})
    def test_terminal_and_error_fail_closed(self):
        from commitverdict.executors.external_task import ClaudeEvents, OpenCodeEvents, AdapterFailure
        for parser in (ClaudeEvents(),OpenCodeEvents()):
            with self.assertRaises(AdapterFailure): parser.result(0)
            with self.assertRaises(AdapterFailure): parser.consume(b"not JSON")
    def test_opencode_rejects_glob_scope(self):
        from commitverdict.executors.external_task import command
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d).resolve()
            cwd=root/"work";cwd.mkdir()
            home=root/"profile";home.mkdir(mode=0o700)
            cfg=root/"cfg";cfg.mkdir()
            spec={"kind":"opencode-cli","binary":sys.executable,"home":str(home),"model":"fixture/model","task":"fixture","allow_cloud_context":True}
            with self.assertRaises(ValueError): command(spec,cwd,cfg,["src/*.py"])
    def test_claude_rejects_missing_and_public_key_file(self):
        from commitverdict.executors.external_task import private_api_key,AdapterFailure
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)
            with self.assertRaisesRegex(AdapterFailure,"provider_auth_required"): private_api_key(p)
            key=p/"api-key";key.write_text("synthetic-key");key.chmod(0o644)
            with self.assertRaisesRegex(AdapterFailure,"provider_auth_required"): private_api_key(p)
