#!/usr/bin/env python3
"""Opt-in engineering benchmark on a pinned public wtui package slice.

The independent tests never enter the OmO checkout. All three trials start from
the same committed source and use the same Docker behavioral gate. The bare arm
uses the bounded native adapter, not the default unrestricted OmO CLI. The
lean arm replaces model review with a deterministic diff check. This measures
engineering execution and controller overhead, not the whole Hermes chat.
"""
import argparse, json, os, pathlib, shutil, subprocess, sys, tempfile, time, uuid
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from harness.controller import loop
from harness.omo.omo_chat import ask, OmoChatError
REV = "8878cf5f1a851885bd29020b1580a051ae0b5e8e"
IMAGE = "sha256:4d2cf55d41880773be5cf6ad35fbdd53d3555d44e476a7892594482eac973bbe"
TASK = ("Update InertText in text.go so each malformed UTF-8 byte is rendered as '?' "
        "while a genuinely encoded U+FFFD replacement character remains unchanged. "
        "Keep the function signature and existing sanitization, rune limit and ellipsis behavior. "
        "Only edit text.go; do not change tests.")
TEST = r'''package ai
import "testing"
func TestIndependentUTF8(t *testing.T) {
 cases:=[]struct{in string; max int; want string}{
   {"a\xffb",8,"a?b"},
   {"a\xff\xfeb",8,"a??b"},
   {"\xef\xbf\xbd",1,"\xef\xbf\xbd"},
   {"\xc3\xa9\xff\xef\xbf\xbd",3,"\xc3\xa9?\xef\xbf\xbd"},
   {"\xf0\x80\x80\x80",3,"??…"},
   {"\xffab",2,"?…"},
   {"\xffab",0,""},
 }
 for _,c:=range cases { if got:=InertText(c.in,c.max);got!=c.want {t.Errorf("(%q,%d)=%q, want %q",c.in,c.max,got,c.want)} }
}
'''
def git(w,*args):
 return subprocess.check_output(["git","-c","core.hooksPath=/dev/null","-c","user.name=Benchmark","-c","user.email=benchmark@example.invalid",*args],cwd=w)
def gate(tree, socket, image, independent=True):
 """Trusted gate: copy fixed files only, no Git or credentials, read-only/no-network Docker."""
 with tempfile.TemporaryDirectory(prefix="wtui-gate-") as d:
  p=pathlib.Path(d).resolve(); cfg=p/"config"; cfg.mkdir(); w=p/"work"; w.mkdir()
  # Docker Desktop maps bind permissions; only the source files are copied.
  for name in ("text.go","text_test.go"):
   f=tree/name
   if f.is_symlink() or not f.is_file() or f.stat().st_size>100_000: return False
   shutil.copyfile(f,w/name)
  if independent: (w/"independent_test.go").write_text(TEST)
  binary=shutil.which("docker") or "/usr/local/bin/docker"
  n="harness-wtui-bench-"+uuid.uuid4().hex[:12]
  cli=[binary,"--config",str(cfg),"--host",socket]
  cmd=[*cli,"run","--name",n,"--rm","--pull=never","--network=none","--read-only",
       "--cap-drop=ALL","--security-opt=no-new-privileges","--tmpfs=/tmp:rw,exec,nosuid,nodev,size=512m",
       "--user=1000:1000","--memory=1536m","--cpus=2","--pids-limit=80",
       "--mount",f"type=bind,src={w},dst=/work,readonly","--workdir=/work",
       "-e","GOCACHE=/tmp/cache","-e","GO111MODULE=off","-e","GOPROXY=off","-e","GOTOOLCHAIN=local","-e","CGO_ENABLED=0",
       image,"go","test","-count=1","-timeout=15s","."]
  try:
   r=subprocess.run(cmd,capture_output=True,timeout=85)
   return r.returncode==0
  except subprocess.TimeoutExpired: return False
  finally: subprocess.run([*cli,"rm","-f",n],capture_output=True,timeout=15)
def snapshot(repo,dest):
 dest.mkdir()
 for name in ("text.go","text_test.go"):
  (dest/name).write_bytes(git(repo,"show",f"{REV}:internal/ai/{name}"))
 git(dest,"init","-q");git(dest,"add",".");git(dest,"commit","-qm","Public wtui package slice")
def reference(source):
 return source.replace('"strings"','"strings"\n "unicode/utf8"').replace('for _, r := range s {','for len(s)>0 {\n r,n := utf8.DecodeRuneInString(s)\n s=s[n:]\n if r==utf8.RuneError && n==1 {r=\'?\'}')
def clean_scope(tree):
 return git(tree,"diff","--name-only","HEAD").decode().splitlines()==["text.go"] and not git(tree,"ls-files","--others","--exclude-standard").strip()
def bench(repo,socket,image,output,run_cloud):
 if not socket.startswith("unix:///") or not image.startswith("sha256:"): raise SystemExit("Local Docker and immutable image required")
 with tempfile.TemporaryDirectory(prefix="wtui-bench-") as temp:
  root=pathlib.Path(temp).resolve()
  seed=root/"seed";snapshot(repo,seed)
  assert gate(seed,socket,image,False),"Original public tests must pass"
  assert not gate(seed,socket,image,True),"Independent test must reject base"
  ref=root/"reference"; snapshot(repo,ref); (ref/"text.go").write_text(reference((ref/"text.go").read_text()))
  assert gate(ref,socket,image,True),"Reference must pass all tests"
  result={"revision":REV,"scope":"public internal/ai/text.go and text_test.go, isolated slice","calibration":{"existing":True,"base_rejected":True,"reference_passed":True},"image":image,"task":TASK,"trials":[]}
  if not run_cloud: print(json.dumps(result));return
  env={"HARNESS_OMO_HOME":str(pathlib.Path.home()),"HARNESS_OMO_BIN":shutil.which("omo")}
  if not env["HARNESS_OMO_BIN"]: raise SystemExit("OmO missing")
  os.environ.update(env)
  def save(row):
   result["trials"].append(row);output.write_text(json.dumps(result,indent=2)+"\n");print(json.dumps(row),flush=True)
  # Baseline: same direct native adapter, no controller; run independent tests externally.
  plain=root/"plain";snapshot(repo,plain);usage={};route={};begin=time.monotonic()
  try:
   ask(json.dumps({"task":TASK,"writable_files":["text.go"],"instructions":"Follow the requested workflow in this checkout. Leave build, tests and review to the controller."}),cwd=plain,engineering=True,workflow="direct",tool_names=["read","edit","write"],block_mcp=True,usage=usage,route_info=route,timeout=120)
   elapsed=time.monotonic()-begin; accepted=clean_scope(plain) and gate(plain,socket,image)
   save({"mode":"bounded_omo","status":"passed" if accepted else "failed","model_seconds":round(elapsed,3),"total_seconds":round(time.monotonic()-begin,3),"tokens":usage,"route":route})
  except OmoChatError as e:
   save({"mode":"bounded_omo","status":"error","code":e.code,"prompt_attempted":e.dispatched,"route":route})
   if e.code in {"provider_rate_limit","provider_auth_failure","provider_quota"}:
    for mode in ("full_controller","lean_controller"): save({"mode":mode,"status":"not_run","reason":"provider_unavailable"})
    return
  # Full and lean use the actual controller and native task adapter; same gate, same one edit.
  for mode in ("full_controller","lean_controller"):
   outer=root/mode;outer.mkdir();spec=outer/"native-task.json"
   spec.write_text(json.dumps({"task":TASK,"files":["text.go"],"workflow":"direct","tools":["read","edit","write"],"home":env["HARNESS_OMO_HOME"],"binary":env["HARNESS_OMO_BIN"],"native_block_mcp":True}))
   adapter=(sys.executable,"-I",str(ROOT/"harness/controller/native_task.py"),str(spec))
   check=(sys.executable,"-I",str(pathlib.Path(__file__).resolve()),"gate","--socket",socket,"--image",image)
   reviewer=loop.Gate("omo-diff-review",adapter) if mode=="full_controller" else loop.Gate("deterministic-diff",(shutil.which("git") or "/usr/bin/git","diff","--check","HEAD^","HEAD"))
   policy=loop.Policy(routes=(loop.Route("omo-native-direct",adapter),),gates=(loop.Gate("docker-behavior",check),),reviewer=reviewer,allowed_paths=("text.go",),max_attempts=1,total_seconds=240,step_seconds=120)
   loop._validate(policy)
   start=time.monotonic()
   try:
    state=loop.run(seed,outer/"run",policy)
    # Save only role/route/token/check information; never the raw prompt, paths, or logs.
    events=[{k:e[k] for k in ("event","kind","type","name","result","elapsed_seconds","metrics") if k in e} for e in state["events"] if "metrics" in e and isinstance(e.get("metrics"),dict)]
    save({"mode":mode,"status":state["status"],"reason":state["reason"],"total_seconds":round(time.monotonic()-start,3),"attempts":state["attempt"],"metering":state["metering"],"events":events,"accepted_commit":state.get("commit")})
    if any(e.get("metrics",{}).get("native_diagnostic",{}).get("code")=="provider_rate_limit" for e in events):
     if mode=="full_controller": save({"mode":"lean_controller","status":"not_run","reason":"provider_unavailable"})
     return
   except Exception as error: save({"mode":mode,"status":"error","code":type(error).__name__})
def main():
 p=argparse.ArgumentParser();p.add_argument("mode",choices=["bench","gate"]);p.add_argument("--repo",type=pathlib.Path);p.add_argument("--socket",required=True);p.add_argument("--image",default=IMAGE);p.add_argument("--output",type=pathlib.Path);p.add_argument("--run-cloud",action="store_true");a=p.parse_args()
 if a.mode=="gate": sys.exit(0 if gate(pathlib.Path.cwd(),a.socket,a.image) else 1)
 if not a.repo or (a.run_cloud and not a.output): p.error("--repo and --output for cloud run required")
 bench(a.repo,a.socket,a.image,a.output,a.run_cloud)
if __name__=="__main__":main()
