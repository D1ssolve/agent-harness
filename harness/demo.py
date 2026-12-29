"""Network-free end-to-end example. No external data, executors or profile commands."""
from pathlib import Path
import json
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from harness import __version__, synthesis, verification
from harness.controller import loop


def run():
    from harness.cli import candidate_policy, read_json, verify

    with TemporaryDirectory(prefix="axiom-demo-") as directory:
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
            args = SimpleNamespace(mode="verify", repo=repo, base=base, candidate=git("rev-parse", "HEAD"),
                                   output=root / str(k), profile=config, trust_host=True, patch=None)
            receipt = verify(args)
            row = receipt["attempts"][0] if receipt["attempts"] else {}
            checks = {c["name"]: c["result"] for c in row.get("checks", [])}
            trials.append({"offset": k, "decision": receipt["decision"], "checks": checks})
            if receipt["decision"] == "accepted":
                policy, _ = candidate_policy(args)
                saved = read_json(args.output / "receipt.json")
                trials[-1]["audit"] = verification.audit(policy, saved)["decision"]
                return None
            if checks != {"visible": "pass", "held-out": "exit_1", "minimality": "not_run"}:
                raise ValueError("unexpected_demo_failure")
            return receipt["counterexamples"][0]["example"]["input"]

        result = synthesis.refine(range(4), accepts, refute, limit=4)
        passed = (result.status == "accepted" and result.candidate == 3 and result.examples == (1,)
                  and [t["offset"] for t in trials] == [0, 3] and trials[-1].get("audit") == "consistent")
        return {"engine_version": __version__, "passed": passed, "formula": "(items + offset) // 4",
                "counterexamples": list(result.examples), "examined": result.attempts, "trials": trials}
