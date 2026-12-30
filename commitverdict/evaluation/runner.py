"""Compare trusted, built-in controls through the isolated engineering controller."""
import hashlib
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile

from commitverdict.controller import loop

from . import corpus
from .cases import Case
from .paired import compare_reports


# All subprocess programs and candidate contents are checked-in fixtures, not user/model output.
_BUDGET = {"max_attempts": 1, "step_seconds": 20, "total_seconds": 90}
_VARIANTS = ("wrong", "reference")
_STAND_IN = "fixture-review"


def _git(repo, *args):
    env = {**loop._env(repo.parent),
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
           "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"}
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture",
                           "-c", "user.email=fixture@localhost", *args],
                          cwd=repo, env=env, capture_output=True, check=True, timeout=30).stdout


def _implementation_sha256():
    digest = hashlib.sha256()
    for module in (__file__, loop.__file__, corpus.__file__):
        digest.update(hashlib.sha256(Path(module).read_bytes()).digest())
    return digest.hexdigest()


def _terminal_stage(receipt):
    attempt = receipt["attempts"][-1] if receipt["attempts"] else None
    if not attempt or attempt["executor"]["result"] == "not_run":
        return "setup"
    if attempt["executor"]["result"] != "pass":
        return "executor"
    if not attempt["candidate_sha"]:
        return "candidate"
    return next((entry["name"] for entry in reversed(attempt["checks"])
                 if entry["result"] not in ("not_run", "not_applicable")), "candidate")


def _run_case(case: Case, root: Path, order=_VARIANTS, *, verification=None):
    repo = root / "source"
    corpus.export_case(case, repo)
    (root / "home").mkdir()
    (root / "tmp").mkdir()
    for command in (("init", "-q"), ("add", "--", "solution.py", "test_visible.py", "TASK.md"),
                    ("commit", "-qm", case.id)):
        _git(repo, *command)
    base = _git(repo, "rev-parse", "HEAD").decode().strip()

    # Gate inputs stay out of the candidate repository and its worktrees.
    private_check = root / "acceptance.py"
    private_check.write_text("import sys\nfrom pathlib import Path\n"
                             "sys.path.insert(0, str(Path.cwd()))\n" + corpus.render_checks(case.held_out)
                             + "\nif __name__ == '__main__':\n    unittest.main()\n", encoding="utf-8")
    visible = loop.Gate("visible", (sys.executable, "-I", "-c",
                        "import sys, unittest; sys.path.insert(0, '.'); unittest.main(module='test_visible')"))
    held_out = loop.Gate("held-out", (sys.executable, "-I", str(private_check)))
    reviewer = loop.Gate(_STAND_IN, (sys.executable, "-I", "-c",
                         "from pathlib import Path; compile(Path('solution.py').read_bytes(), 'solution.py', 'exec')"))

    candidates = dict(zip(_VARIANTS, (case.buggy + "\n# unchanged behavior", case.reference)))
    rows = []
    for label in order:
        content = candidates[label] + "\n"
        edit = "from pathlib import Path; Path('solution.py').write_text(" + repr(content) + ", encoding='utf-8')"
        policy = loop.Policy((loop.Route(label, (sys.executable, "-I", "-c", edit)),),
                             (visible, held_out), reviewer, ("solution.py",), verification=verification, **_BUDGET)
        state = loop.run(repo, root / label, policy)
        receipt = state["verification_receipt"]
        outcome = receipt["decision"]
        terminal = _terminal_stage(receipt)
        expected = ("exhausted", "held-out", ["pass", "exit_1", "not_run"]) if label == "wrong" else (
            "accepted", _STAND_IN, ["pass", "pass", "pass"])
        attempt = receipt["attempts"][-1] if receipt["attempts"] else {}
        observed = (outcome, terminal, [c["result"] for c in attempt.get("checks", [])])
        passed = (observed == expected and receipt["base_sha"] == base
                  and bool(attempt.get("candidate_sha"))
                  and (receipt["accepted_sha"] == attempt["candidate_sha"] if label == "reference"
                       else receipt["accepted_sha"] is None))
        rows.append({"case": case.id, "fixture_sha256": corpus.fingerprint(case),
                     "configuration": label, "candidate_content_sha256": hashlib.sha256(content.encode()).hexdigest(),
                     "decision": outcome, "terminal_stage": terminal, "control_passed": passed,
                     "elapsed_seconds": round(state["elapsed_seconds"], 3), "attempts": state["attempt"],
                     "interventions": 0, "usage": state.get("usage"), "cost": state.get("cost"),
                     "verification_receipt": receipt})
    intact = (_git(repo, "rev-parse", "HEAD").decode().strip() == base
              and not _git(repo, "status", "--porcelain"))
    return rows, intact


def compare(cases: list[Case]) -> dict:
    return _report(cases, [_VARIANTS] * len(cases))


def run_paired(cases: list[Case]) -> dict:
    """Run both controls once per case, alternating AB/BA by the given (canonical) case order."""
    orders = [_VARIANTS if index % 2 == 0 else _VARIANTS[::-1] for index in range(len(cases))]
    report = _report(cases, orders)
    return {"version": 1, "mode": "paired-offline-controls",
            "execution_order": [{"case": case.id, "order": list(order)} for case, order in zip(cases, orders)],
            "controls_passed": report["controls_passed"], "report": report,
            "comparison": compare_reports(report, report, *_VARIANTS)}


def _report(cases: list[Case], orders) -> dict:
    if not cases:
        raise ValueError("select at least one case")
    trials = []
    intact = True
    with tempfile.TemporaryDirectory(prefix="commitverdict-eval-") as tmp:
        for case, order in zip(cases, orders):
            root = Path(tmp).resolve() / case.id
            root.mkdir()
            rows, unchanged = _run_case(case, root, order)
            intact = intact and unchanged
            trials.extend(rows)

    aggregates = {}
    for label in _VARIANTS:
        rows = [row for row in trials if row["configuration"] == label]
        aggregates[label] = {"trials": len(rows), "accepted": sum(row["decision"] == "accepted" for row in rows),
                             "acceptance_rate": sum(row["decision"] == "accepted" for row in rows) / len(rows),
                             "median_seconds": round(statistics.median(row["elapsed_seconds"] for row in rows), 3),
                             "interventions": sum(row["interventions"] for row in rows)}
    return {"version": 1, "mode": "offline-controls", "model_used": False, "reviewer": _STAND_IN,
            "implementation_sha256": _implementation_sha256(), "python": sys.version.split()[0],
            "budget": dict(_BUDGET), "source_repos_unchanged": intact,
            "controls_passed": intact and all(row["control_passed"] for row in trials),
            "comparisons": aggregates, "trials": trials}
