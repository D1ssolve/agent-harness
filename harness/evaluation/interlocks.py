"""Five deterministic semantic mutations, executed through the real v2 controller."""
from pathlib import Path
from tempfile import TemporaryDirectory

from .cases import CASES, Case
from .corpus import audit
from .runner import _run_case

FIXTURES = (
    *(c for c in CASES if c.id in {"page-count", "idempotent-count"}),
    Case("optimistic-concurrency", "Only a writer holding the current version may increment it.",
         "def update(version, expected): return version + 1",
         "def update(version, expected): return version + 1 if version == expected else version",
         "self.assertEqual(update(0, 0), 1)", "self.assertEqual(update(update(0, 0), 0), 1)"),
    Case("terminal-state", "Only pending orders can become paid.",
         "def pay(state): return 'paid'",
         "def pay(state): return 'paid' if state == 'pending' else state",
         "self.assertEqual(pay('pending'), 'paid')", "self.assertEqual(pay('cancelled'), 'cancelled')"),
    Case("tenant-boundary", "Only admins of the same tenant may edit.",
         "def edit(admin, tenant, owner): return admin",
         "def edit(admin, tenant, owner): return admin and tenant == owner",
         "self.assertTrue(edit(True, 'a', 'a'))",
         "self.assertFalse(edit(True, 'a', 'b'))\nself.assertFalse(edit(False, 'a', 'a'))"),
)


def run():
    controls = []
    for case in FIXTURES:
        rules = {"spec": {"goal": case.task, "criteria": [case.task]},
                 "invariants": [{"id": case.id, "criterion": 1, "check": "held-out"}]}
        with TemporaryDirectory() as directory:
            rows, intact = _run_case(case, Path(directory).resolve(), verification=rules)
        controls.append({"audit": audit(case), "intact": intact, "runs": rows})
    ok = all(c["intact"] and c["audit"]["verified"] and
             all(r["control_passed"] and r["verification_receipt"]["version"] == 2
                 for r in c["runs"]) for c in controls)
    runs = [row for c in controls for row in c["runs"]]
    wrong = [row for row in runs if row["configuration"] == "wrong"]
    right = [row for row in runs if row["configuration"] == "reference"]
    metrics = {
        "kind": "deterministic_fixtures", "wrong": len(wrong), "reference": len(right),
        "visible_only": {"false_accepts": sum(c["audit"]["base_visible"] == "pass" for c in controls),
                         "false_rejects": sum(c["audit"]["reference_visible"] != "pass" for c in controls)},
        "controller": {"false_accepts": sum(r["decision"] == "accepted" for r in wrong),
                       "false_rejects": sum(r["decision"] != "accepted" for r in right)},
        "elapsed_seconds": round(sum(r["elapsed_seconds"] for r in runs), 3),
        "interventions": sum(r["interventions"] for r in runs), "tokens": None, "cost": None,
    }
    return {"passed": ok, "metrics": metrics, "controls": controls}
