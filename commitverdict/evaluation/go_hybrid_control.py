"""Run a cloud/hybrid Go calibration with fixed executors, no model or network."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from ..controller.loop import Gate, Policy, Route, run
from .paired import compare_reports


HEADER = "package fixture\n\n"
TEST_HEADER = 'package fixture\nimport "testing"\n'
BUDGET = {"max_attempts": 2, "step_seconds": 40, "total_seconds": 140}
CASES = (
    {
        "id": "last-equal", "task": "Return the last index of a target or -1 if absent.",
        "starter": "func lastEqual(v []int, want int) int { return 0 }",
        "local": "func lastEqual(v []int, want int) int { for i:=len(v)-1;i>=0;i-- {if v[i]==want {return i}};return -1 }",
        "cloud": "func lastEqual(v []int, want int) int { out:=-1;for i,n:=range v {if n==want {out=i}};return out }",
        "visible": 'if lastEqual([]int{3,1,3,2},3)!=2 {t.Fatal("last")}',
        "heldout": 'if lastEqual(nil,8)!=-1 || lastEqual([]int{-1,-1},-1)!=1 {t.Fatal("empty or repeated")}',
        "expected_attempts": 1,
    },
    {
        "id": "chunk-total", "task": "Count nonempty chunks; a nonpositive size or item count yields zero.",
        "starter": "func chunkTotal(n, size int) int { return 1 }",
        "local": "func chunkTotal(n, size int) int { if n<=0 || size<=0 {return 0};return (n+size-1)/size }",
        "cloud": "func chunkTotal(n, size int) int { if n<=0 || size<=0 {return 0};return (n-1)/size+1 }",
        "visible": 'if chunkTotal(17,4)!=5 || chunkTotal(0,4)!=0 || chunkTotal(5,0)!=0 {t.Fatal("chunk rules")}',
        "heldout": 'max:=int(^uint(0)>>1);if chunkTotal(max,max)!=1 || chunkTotal(max,2)!=max/2+1 {t.Fatal("overflow")}',
        "expected_attempts": 2,
    },
)


def _git(repo, env, *argv):
    return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Bench",
                                    "-c", "user.email=bench@example.invalid", *argv],
                                   cwd=repo, env=env, text=True, timeout=20).strip()


def _reference_route(label, function):
    code = ("import json, os; from pathlib import Path; "
            f"Path('solution.go').write_text({(HEADER+function+chr(10))!r}); "
            "m=Path(os.environ['COMMITVERDICT_METRICS_FILE']); "
            "m.write_text(json.dumps({'tokens': {'total': 7}}))")
    return Route(label, (sys.executable, "-I", "-c", code))


def _measure(repo, folder, env, trusted_gates, case, tag):
    cloud = _reference_route("cloud-fixture", case["cloud"])
    routes = (cloud,) if tag == "cloud" else (_reference_route("local-fixture", case["local"]), cloud)
    visible, heldout = trusted_gates
    policy = Policy(routes, (visible,), heldout, ("solution.go",), **BUDGET)
    result = run(repo, folder, policy)
    rec = result["verification_receipt"]
    assert _git(repo, env, "status", "--porcelain") == ""
    assert result["status"] == "accepted" and rec["accepted_sha"]
    assert _git(repo, env, "rev-parse", "HEAD") == rec["base_sha"]
    assert rec["attempts"][-1]["checks"][-1]["result"] == "pass"
    expected = case["expected_attempts"] if tag == "hybrid" else 1
    assert len(rec["attempts"]) == expected
    assert result["usage"]["total"] == expected * 7 and result["cost"] is None
    failed_local = expected > 1
    if failed_local:
        first = rec["attempts"][0]
        assert first["executor"]["name"] == "local-fixture"
        assert first["checks"][0]["result"] == "pass" and first["checks"][-1]["result"] == "exit_1"
        assert first["failure"]["next_action"] == "fallback" and first["failure"]["rollback_recorded"]
    return {"configuration":tag,"case":case["id"],
            "fixture_sha256":hashlib.sha256(json.dumps(case,sort_keys=True).encode()).hexdigest(),
            "decision":rec["decision"],"terminal_stage":"accepted","elapsed_seconds":result["elapsed_seconds"],
            "attempts":expected,"interventions":0,"usage":result["usage"],"cost":None,
            "executors":[a["executor"]["name"] for a in rec["attempts"]],
            "verified_local_fallback": failed_local,
            "verification_receipt":{k:rec[k] for k in ("base_sha","decision","accepted_sha")}}


def rehearse():
    go=shutil.which("go")
    if not go:
        raise ValueError("Go SDK required")
    sides={"cloud":[],"hybrid":[]}
    with tempfile.TemporaryDirectory(prefix="go-hybrid-control-") as temp:
        root=Path(temp).resolve()
        env={"HOME":str(root), "PATH":os.defpath,"GIT_CONFIG_GLOBAL":os.devnull,
             "GIT_CONFIG_NOSYSTEM":"1","GOTOOLCHAIN":"local","GOPROXY":"off","GOSUMDB":"off",
             "GOENV":"off","GOWORK":"off","CGO_ENABLED":"0","GOCACHE":str(root/"gocache")}
        wrapper=root/"go-offline.py"
        wrapper.write_text(
            "import os,sys; from pathlib import Path; from shutil import copyfile; "
            "hidden=os.environ.get('COMMITVERDICT_ROLE')=='review'; "
            "copyfile(sys.argv[1], 'heldout_test.go') if hidden else None; "
            """Path(os.environ['COMMITVERDICT_METRICS_FILE']).write_text('{  "tokens": {"total": 0}}') if hidden else None; """
            f"os.execve({go!r}, [{go!r},'test','-count=1','-timeout=5s','./...'],{env!r})"
        )
        for index,case in enumerate(CASES):
            repo=root/case["id"]
            repo.mkdir()
            private=root/(case["id"]+"-heldout.go")
            private.write_text(TEST_HEADER+"func TestHeldout(t *testing.T) {"+case["heldout"]+"}\n")
            (repo/"go.mod").write_text("module example.invalid/fixture\n\ngo 1.22\n")
            (repo/"solution.go").write_text(HEADER+case["starter"]+"\n")
            (repo/"visible_test.go").write_text(TEST_HEADER+"func TestVisible(t *testing.T) {"+case["visible"]+"}\n")
            _git(repo,env,"init","-q","-b","main")
            _git(repo,env,"add","--","go.mod","solution.go","visible_test.go")
            _git(repo,env,"commit","-qm","Synthetic baseline")
            cmd=(sys.executable,"-I",str(wrapper),str(private))
            # The private test is introduced only in the independent review worktree.
            for side in (("cloud","hybrid") if index%2==0 else ("hybrid","cloud")):
                sides[side].append(_measure(repo,root/(case["id"]+"-"+side),env,
                                            (Gate("go-visible",cmd),Gate("go-heldout",cmd)),case,side))
    reports={k:{"mode":"go-hybrid-controls","model_used":False,"reviewer":"go-heldout",
                "budget":dict(BUDGET),"version":1,"trials":v} for k,v in sides.items()}
    return {"version":1,"mode":"go-hybrid-controls","model_calls":0,"reports":reports,
            "comparison":compare_reports(reports["cloud"],reports["hybrid"],"cloud","hybrid")}
