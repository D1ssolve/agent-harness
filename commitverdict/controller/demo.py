"""Provision a reproducible synthetic Go job for the local MCP server."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
BASE = "package calc\n\nfunc Sum(a, b int) int { return a - b }\n"
TASK = "Correct Sum so it adds its arguments. Preserve package calc, function name, parameters and the single return expression. Provide only the requested JSON."
# The complete candidate is a package, one function, and one arithmetic operation.
FORM = re.compile(rb"\s*package\s+calc\s+func\s+Sum\s*\(\s*a\s*,\s*b\s+int\s*\)\s*int\s*\{\s*return\s+a\s*([+*-])\s*b\s*\}\s*")
TESTS = '''package calc
import "testing"
func TestSum(t *testing.T) {
    for _, v := range [][3]int{{40,2,42},{-1,1,0},{3,-5,-2}} {
        if got := Sum(v[0],v[1]); got != v[2] { t.Fatalf("got %d, want %d",got,v[2]) }
    }
}
'''
PUBLISHABLE_METRICS = {"tokens": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0}, "cost": 0}


def fixture_command(action):
    path = Path("calc.go")
    if action == "_fix":
        if path.read_text() != BASE:
            return 1
        path.write_text(BASE.replace("a - b", "a + b"))
    else:
        match = FORM.fullmatch(path.read_bytes())
        if not match or (action == "_review" and match[1] != b"+"):
            return 1
    report = os.getenv("COMMITVERDICT_METRICS_FILE")
    if report and action in ("_fix", "_review"):
        Path(report).write_text(json.dumps(PUBLISHABLE_METRICS))
    return 0


def write_json(path, data):
    with path.open("x") as stream:
        json.dump(data, stream, indent=2, allow_nan=False)
        stream.write("\n")


def prepare(control, name, local_config=None, cloud_config=None, *, allow_native=False, native_baseline=False):
    if native_baseline and (local_config or cloud_config):
        raise ValueError("Native baseline uses the configured OmO account")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
        raise ValueError("invalid job name")
    go = shutil.which("go")
    if not go:
        raise ValueError("Go SDK required")
    control = Path(control).resolve()
    job = control / "jobs" / (name + ".json")
    job.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if job.exists():
        raise FileExistsError(job)
    fixture = control / "fixtures" / name
    fixture.mkdir(parents=True, mode=0o700, exist_ok=False)
    prefix = [sys.executable, "-I", str(HERE / "demo.py")]
    routes = []
    reviewer = {"name": "fixture-review", "argv": prefix + ["_review"]}
    try:
        for label, file in (("local", local_config), ("cloud", cloud_config)):
            if not file:
                continue
            from commitverdict.controller import worker

            config = json.loads(Path(file).read_text())
            if set(config) - {"model", "allow_external_transfer", "timeout", "edit_mode", "edit_anchor"} or set(config["model"]) - {"url", "id", "key_file", "cost"}:
                raise ValueError("unsupported route fields")
            if label == "local":
                config["allow_external_transfer"] = False
            elif {"edit_mode", "edit_anchor"} & set(config):
                raise ValueError("exact replacement is local-only")
            if "key_file" in config["model"] and not Path(config["model"]["key_file"]).is_absolute():
                raise ValueError("key_file must be absolute")
            worker.route(config)
            worker.exact_mode(config)
            worker.edit_anchor(config)
            omo = shutil.which("omo")
            if not omo:
                raise ValueError("OmO Native required")
            config.update(task=TASK, file="calc.go", omo=omo)
            config_path = fixture / f"{label}.json"
            write_json(config_path, config)
            argv = [sys.executable, "-I", str(HERE / "worker.py"), str(config_path)]
            routes.append({"name": label, "argv": argv})
            reviewer = {"name": f"{label}-review", "argv": argv}
        repo = fixture / "source"
        repo.mkdir()
        (repo / "go.mod").write_text("module example.invalid/demo\n\ngo 1.22\n")
        (repo / "calc.go").write_text(BASE)
        (repo / "calc_test.go").write_text(TESTS)
        env = {"PATH": os.defpath, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z"}
        for args in (["init", "-q", "-b", "main"], ["add", "--", "go.mod", "calc.go", "calc_test.go"],
                     ["commit", "-qm", "Synthetic Sum fixture"]):
            subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture",
                            "-c", "user.email=fixture@localhost", *args], cwd=repo, env=env,
                           check=True, timeout=15)
        spec = {"repo": str(repo), "routes": routes or [{"name": "fixture", "argv": prefix + ["_fix"]}],
                "gates": [{"name": "arithmetic-form", "argv": prefix + ["_shape"]},
                          {"name": "build", "argv": [go, "build", "./..."]},
                          {"name": "unit", "argv": [go, "test", "./..."]}],
                "reviewer": reviewer, "allowed_paths": ["calc.go"], "max_attempts": 2,
                "step_seconds": 90, "total_seconds": 300}
        if native_baseline:
            spec["native_baseline_task"] = "Correct Sum so it adds its arguments. Preserve the signature and the single return expression."
            spec["gates"].append({"name":"static-analysis", "argv":[go, "vet", "./..."]})
        if allow_native or native_baseline:
            spec["allow_native_engineering"] = True
        # Link publishes a complete profile only when the destination is absent.
        with tempfile.NamedTemporaryFile(dir=job.parent, mode="w", delete=False) as temp:
            json.dump(spec, temp, indent=2)
        try:
            os.link(temp.name, job)
        finally:
            os.unlink(temp.name)
    except BaseException:
        shutil.rmtree(fixture)
        raise
    return job


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] in (["_fix"], ["_review"], ["_shape"]):
        sys.exit(fixture_command(sys.argv[1]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control", type=Path, default=ROOT / ".runtime" / "control")
    parser.add_argument("--name", default="demo")
    parser.add_argument("--local-config", type=Path)
    parser.add_argument("--cloud-config", type=Path)
    parser.add_argument("--allow-native", action="store_true", help="Allow OmO to process this synthetic repository via its configured account")
    parser.add_argument("--native-baseline", action="store_true", help="Use the existing OmO account for execution and a separate diff review of the Go fixture")
    args = parser.parse_args()
    print(prepare(args.control, args.name, args.local_config, args.cloud_config, allow_native=args.allow_native, native_baseline=args.native_baseline))
