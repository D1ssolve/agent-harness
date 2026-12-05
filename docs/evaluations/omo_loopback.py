"""Offline smoke test: actual OmO, synthetic provider, real engineering MCP and Go gates."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import asyncio, json, shutil, subprocess, sys, tempfile, threading
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

root = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(root))
from harness.controller import demo
synthetic = "package calc\n\nfunc Sum(a, b int) int { return a + b }\n"
OBS=[]
OPTIONS={"reject":False, "auth":False}
class Local(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_POST(self):
        try:
            assert self.path=="/v1/chat/completions", self.path
            data=json.loads(self.rfile.read(min(int(self.headers["Content-Length"]),1000000)))
            messages=data["messages"]; names={t["function"]["name"]:t["function"] for t in data.get("tools") or []}
            user=next((m for m in reversed(messages) if m.get("role")=="user"),{})
            body=json.dumps(user.get("content",""))
            history=[m for m in messages if m.get("role")=="tool"]
            phase="review" if "Review the following candidate independently" in body else "executor"
            eq=" + " in body
            OBS.append({"phase":phase,"model":data.get("model"),"tools":sorted(names),
                        "has_diff":eq if phase=="review" else None,"tool_results":len(history)})
            if OPTIONS["auth"]:
                raw=json.dumps({"error":{"message":"Synthetic invalid API key","type":"invalid_request_error","code":"invalid_api_key"}}).encode()
                self.send_response(401);self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw);return
            if phase=="executor" and "update_goal" in names and len(history)==1:
                output={"tool_calls":[{"index":0,"id":"call_goal","type":"function","function":{
                    "name":"update_goal","arguments":json.dumps({"status":"complete"})}}]}
                finish="tool_calls"
            elif phase=="review":
                assert not names and eq, (phase,list(names))
                result=({"approved":False,"finding":"correctness","severity":"high","file":"calc.go","line":3,
                    "explanation":"Synthetic rejection for the acceptance test."} if OPTIONS["reject"] else {"approved":True,"finding":"none"})
                output={"content":json.dumps(result)};finish="stop"
            elif not history:
                assert "Correct Sum" in body and "write" in names,(body[-500:],names)
                output={"tool_calls":[{"index":0,"id":"call_write","type":"function","function":{
                    "name":"write","arguments":json.dumps({"path":"calc.go","content":synthetic})}}]}
                finish="tool_calls"
            else:
                output={"content":"Changed the synthetic return expression."};finish="stop"
            chunks=[{"index":0,"delta":{"role":"assistant",**output},"finish_reason":None},
                    {"index":0,"delta":{},"finish_reason":finish}]
            raw=b"".join(b"data: "+json.dumps({"id":"fixture-stream","object":"chat.completion.chunk","created":1,
                 "model":data["model"],"choices":[c]}).encode()+b"\n\n" for c in chunks)+b"data: [DONE]\n\n"
            self.send_response(200);self.send_header("Content-Type","text/event-stream")
            self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw)
        except Exception as e:
            print("fixture_error",repr(e),flush=True)
            self.send_error(400)
async def case(tmp, binary, port, name, provider, model, *, reject=False, auth=False, goal=False):
    control = tmp / "control"
    profile=tmp/name; agent=profile/".omo"/"agent";agent.mkdir(parents=True)
    (agent/"settings.json").write_text(json.dumps({"defaultProvider":provider,"defaultModel":model}))
    (agent/"models.json").write_text(json.dumps({"providers":{provider:{"api":"openai-completions","apiKey":"not-a-secret",
        "baseUrl":f"http://127.0.0.1:{port}/v1","models":[{"id":model}]}}}))
    path=demo.prepare(control,name,native_baseline=True)
    opts=json.loads(path.read_text());opts["step_seconds"]=25;opts["total_seconds"]=80;path.write_text(json.dumps(opts))
    repo=Path(opts["repo"])
    OPTIONS.update(reject=reject,auth=auth)
    first=len(OBS)
    params=StdioServerParameters(command=sys.executable,args=["-I",str(root/"harness/server.py"),str(control)],
       cwd=str(tmp),env={"PATH":"/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
       "HARNESS_OMO_HOME":str(profile),"HARNESS_OMO_BIN":binary})
    async with stdio_client(params) as (inp,out):
        async with ClientSession(inp,out) as session:
            await session.initialize()
            async def call(name,args):
                reply=await session.call_tool(name,arguments=args)
                assert not reply.is_error, reply.content
                return json.loads(reply.content[0].text)
            if goal:
                result = await call("omo_engineer", {"project":name, "request_id":"loopback-"+name,
                    "workflow":"goal", "keep_open":False,
                    "task":{"goal":"Correct Sum so it adds its two arguments.",
                            "criteria":["Change only calc.go", "Preserve the signature and the tests"],
                            "allowed_paths":["calc.go"]}})
            else:
                result=await call("job_start",{"job":name,"request_id":"loopback-"+name})
            print("started",name,result["run_id"],flush=True)
            for _ in range(170):
                result=await call("job_status",{"run_id":result["run_id"]})
                if result["status"] in {"accepted","exhausted","failed","error","interrupted","cancelled"}: break
                await asyncio.sleep(.5)
            receipt=result.get("verification_receipt",{})
            state=json.loads((control/"runs"/result["run_id"]/"run"/"state.json").read_text())
            events=[{"stage":e["stage"],"name":e.get("name"),"metrics":e.get("metrics")} for e in state["events"] if e["stage"].endswith("_result")]
            print(json.dumps({"case":name,"status":result["status"],"reason":result.get("reason"),"receipt":receipt,
                "events":events,"provider_requests":OBS[first:]}),flush=True)
            assert not subprocess.check_output(["git","status","--porcelain"],cwd=repo)
            assert OBS[first:] and {r["model"] for r in OBS[first:]}=={model}
            attempt,=receipt["attempts"]
            if auth:
                assert result["status"]=="exhausted" and not receipt["accepted_sha"]
                assert all(c["result"]=="not_run" for c in attempt["checks"])
                assert attempt["executor"]["native_diagnostic"] == {"code":"provider_auth","prompt_attempted":True}
                assert len(OBS[first:]) == 1
            elif reject:
                assert result["status"]=="exhausted" and not receipt["accepted_sha"]
                assert all(c["result"]=="pass" for c in attempt["checks"][:-1])
                assert attempt["checks"][-1]["finding"]["candidate_sha"]==attempt["candidate_sha"]
            else:
                assert result["status"]=="accepted" and receipt["accepted_sha"]==attempt["candidate_sha"]
                assert attempt["executor"]["name"] == ("omo-native-goal" if goal else "omo-native-direct")
                assert all(c["result"]=="pass" for c in attempt["checks"])
                assert (Path(result["worktree"])/"calc.go").read_text()==synthetic
async def run(tmp, binary, port):
    await case(tmp, binary, port, "accepted", "loopback-a", "fixture-alpha")
    await case(tmp, binary, port, "rejected", "loopback-b", "fixture-beta", reject=True)
    await case(tmp, binary, port, "auth", "loopback-c", "fixture-gamma", auth=True)
    await case(tmp, binary, port, "goal", "loopback-d", "fixture-delta", goal=True)


def main():
    local = Path.home() / ".bun/bin/omo"
    binary = shutil.which("omo") or (str(local) if local.is_file() else None)
    if binary is None or not shutil.which("go"):
        raise SystemExit("OmO and Go must be installed")
    with tempfile.TemporaryDirectory(prefix="omo-loopback-") as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Local) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(run(Path(tmp).resolve(), binary, server.server_port))
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
