"""Network-free end-to-end example. No external data, executors or profile commands."""
from pathlib import Path
import json
import sys
from tempfile import TemporaryDirectory

from commitverdict import __version__, external, synthesis
from commitverdict.controller import loop


def run():
    with TemporaryDirectory(prefix="commitverdict-demo-") as directory:
        root = Path(directory).resolve()
        repo = root / "source"
        for path in [repo, root / "home", root / "tmp"]:
            path.mkdir()
        def git(*args):
            return loop._git(root, repo, *args).decode().strip()
        git("init", "-q")
        path = repo / "offset.txt"
        path.write_text("unset\n")
        git("add", "offset.txt")
        git("commit", "-qm", "Fixture")
        base = git("rev-parse", "HEAD")
        spec = {"goal": "Paginate groups of four", "criteria": ["Return the minimum page count"]}
        def command(name, code):
            return {"name": name, "argv": [sys.executable, "-I", "-c",
                    "from pathlib import Path\nk=int(Path('offset.txt').read_text())\n" + code]}
        profile = {
            "allowed_paths": ["offset.txt"],
            "gates": [
                command("visible", "raise SystemExit((8+k)//4 != 2)"),
                command("held-out", "raise SystemExit(any((n+k)//4 != len(range(0,n,4)) for n in range(17)))"),
            ],
            "reviewer": command("minimality", "for n in range(65):\n p=(n+k)//4\n"
                                " if 4*p < n or 4*(p-1) >= n: raise SystemExit(1)"),
            "verification": {"spec": spec, "invariants": [
                {"id": "PAGES", "criterion": 1, "check": "held-out", "example": {"input": 1, "expected": 1}}]},
        }
        config = root / "operator.json"
        config.write_text(json.dumps(profile))
        trials = []

        def accepts(k, n):
            return (n + k) // 4 == len(range(0, n, 4))

        def refute(k):
            git("checkout", "-q", "--detach", base)
            path.write_text(f"{k}\n")
            git("commit", "-qam", f"Try offset {k}")
            change = external.Change(base=base, candidate=git("rev-parse", "HEAD"))
            output = root / str(k)
            receipt = external.verify(change, repo=repo, profile=config, output=output, trust_host=True)
            row = receipt["attempts"][0] if receipt["attempts"] else {}
            checks = {c["name"]: c["result"] for c in row.get("checks", [])}
            trials.append({"offset": k, "decision": receipt["decision"], "checks": checks,
                           "requested_sha": change.candidate})
            if receipt["decision"] == "accepted":
                audit = external.audit(change, profile=config, receipt=output / "receipt.json")
                trials[-1]["audit"] = audit["decision"]
                trials[-1]["accepted_sha"] = receipt["accepted_sha"]
                return None
            if checks != {"visible": "pass", "held-out": "exit_1", "minimality": "not_run"}:
                raise ValueError("unexpected_demo_failure")
            return receipt["counterexamples"][0]["example"]["input"]

        result = synthesis.refine(range(4), accepts, refute, limit=4)
        passed = (result.status == "accepted" and result.candidate == 3 and result.examples == (1,)
                  and [t["offset"] for t in trials] == [0, 3] and trials[-1].get("audit") == "consistent")
        return {"engine_version": __version__, "passed": passed, "formula": "(items + offset) // 4",
                "counterexamples": list(result.examples), "examined": result.attempts, "trials": trials}


def summarize(result):
    """Render the actual synthetic demo observations; JSON remains the default."""
    lines = ["CommitVerdict offline demo (synthetic pagination fixture)",
             f"Rule: minimal page count; formula: {result['formula']}"]
    for trial in result["trials"]:
        checks = "; ".join(f"{name}={status}" for name, status in trial["checks"].items())
        lines.append(f"offset={trial['offset']}: {checks}; verdict={trial['decision']}")
        lines.append(f"  candidate SHA: {trial['requested_sha']}")
        if "accepted_sha" in trial:
            lines.append(f"  accepted SHA:  {trial['accepted_sha']}; audit={trial['audit']}")
    lines.append(f"Counterexamples: {', '.join(map(str, result['counterexamples'])) or 'none'}")
    lines.append(f"Demo {'PASS' if result['passed'] else 'FAIL'} (not a live agent run)")
    return "\n".join(lines)
