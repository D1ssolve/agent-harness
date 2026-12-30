"""Synthetic demonstration of rechecking prior invariants in nested search."""
from commitverdict.synthesis import Invariant, Stage, recursive_refine


def run():
    observations = []
    generated = []

    def propose_first(_):
        for offset in (0, 3):
            generated.append({"stage": 1, "candidate": [offset, False]})
            yield (offset, False)

    def propose_second(parent):
        for candidate in ((0, True), parent, (parent[0], True)):
            generated.append({"stage": 2, "candidate": list(candidate)})
            yield candidate

    def page_accepts(candidate, items):
        passed = (items + candidate[0]) // 4 == len(range(0, items, 4))
        observations.append({"invariant": "pages", "candidate": list(candidate), "input": items, "passed": passed})
        return passed

    def page_refute(candidate):
        return next((items for items in range(17) if not page_accepts(candidate, items)), None)

    def duplicate_accepts(candidate, deliveries):
        processed = len(set(deliveries)) if candidate[1] else len(deliveries)
        passed = processed == len(set(deliveries))
        observations.append({"invariant": "idempotency", "candidate": list(candidate),
                             "input": list(deliveries), "passed": passed})
        return passed

    def duplicate_refute(candidate):
        return next((r for r in ((), (1,), (1, 1), (1, 2)) if not duplicate_accepts(candidate, r)), None)

    result = recursive_refine(
        [Stage(propose_first, (Invariant("pages", page_accepts, page_refute),)),
         Stage(propose_second, (Invariant("idempotency", duplicate_accepts, duplicate_refute),))],
        None, limit=5)
    passed = (result.status == "accepted" and result.candidate == (3, True)
              and result.examples == (("pages", 1), ("idempotency", (1, 1))) and result.attempts == 5
              and any(r["candidate"] == [0, True] and r["invariant"] == "pages" and not r["passed"]
                      for r in observations)
              and all(any(r["candidate"] == [3, True] and r["invariant"] == name and r["passed"]
                          for r in observations) for name in ("pages", "idempotency")))
    return {"mode": "synthetic-recursive-cegis", "model_used": False, "passed": passed,
            "status": result.status, "candidate": result.candidate, "attempts": result.attempts,
            "counterexamples": [{"invariant": name, "input": witness} for name, witness in result.examples],
            "proposals": generated, "observations": observations}
