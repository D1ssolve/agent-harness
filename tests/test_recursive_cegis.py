"""Recursive search must recheck active invariants and share one budget."""
import json
import subprocess
import sys
import unittest

from commitverdict.synthesis import Invariant, Stage, recursive_refine


class RecursiveCEGISTests(unittest.TestCase):
    def test_cli_fixture_rechecks_prior_invariant_after_correct_new_property(self):
        run = subprocess.run([sys.executable, "-m", "commitverdict", "evaluate", "recursive-cegis"],
                             check=True, capture_output=True, text=True, timeout=15)
        report = json.loads(run.stdout)
        self.assertTrue(report["passed"])
        self.assertFalse(report["model_used"])
        self.assertEqual(report["candidate"], [3, True])
        self.assertEqual(report["attempts"], 5)
        self.assertEqual(report["counterexamples"], [{"invariant": "pages", "input": 1},
                                                     {"invariant": "idempotency", "input": [1, 1]}])
        self.assertIn({"invariant": "pages", "candidate": [0, True], "input": 1, "passed": False},
                      report["observations"])

    def test_backtracking_shares_the_same_budget_and_witness_bank(self):
        # First valid parent 2 has no valid child; discovering witness 1 under
        # that parent must remain available when trying the second parent 4.
        calls = []
        even = Invariant("even", lambda value, unused: value % 2 == 0,
                         lambda value: None if value % 2 == 0 else 1)
        def divisible(value, witness):
            calls.append((value, witness))
            return value % 4 == 0
        four = Invariant("multiple-of-four", divisible, lambda value: None if value % 4 == 0 else 1)
        stages = [Stage(lambda _: (2, 4), (even,)), Stage(lambda parent: (parent,), (four,))]
        result = recursive_refine(stages, None, limit=4)
        self.assertEqual((result.status, result.candidate, result.attempts), ("accepted", 4, 4))
        self.assertEqual(result.examples, (("multiple-of-four", 1),))
        self.assertIn((4, 1), calls)
        self.assertEqual(recursive_refine(stages, None, limit=3).status, "budget")

    def test_budget_never_advances_proposal_generator(self):
        def one(_):
            yield 2
            raise AssertionError("pulled over budget")
        def no_child(_):
            yield 2
            raise AssertionError("pulled over budget")
        even = Invariant("even", lambda value, unused: True, lambda value: None)
        bad = Invariant("bad", lambda value, unused: False, lambda value: 1)
        stages = [Stage(one, (even,)), Stage(no_child, (bad,))]
        self.assertEqual(recursive_refine(stages, None, limit=1).status, "budget")
        self.assertEqual(recursive_refine(stages, None, limit=2).status, "budget")

    def test_inconclusive_and_invalid_counterexample_never_accept(self):
        for refute, accept, reason in ((lambda value: 1, lambda value, witness: True, "invalid_counterexample"),
                                       (lambda value: 1, lambda value, witness: None, "inconclusive_example")):
            stages = [Stage(lambda seed: (seed,), (Invariant("I", accept, refute),))]
            with self.assertRaisesRegex(ValueError, reason):
                recursive_refine(stages, 3)
        def inconclusive(_):
            raise TimeoutError("oracle timeout")
        stages = [Stage(lambda seed: (seed,), (Invariant("I", lambda value, witness: True, inconclusive),))]
        with self.assertRaises(TimeoutError):
            recursive_refine(stages, 3)

    def test_inherited_witnesses_are_bound_to_named_invariants(self):
        invariant = Invariant("I", lambda value, witness: value >= witness, lambda value: None)
        stages = [Stage(lambda _: (1, 2), (invariant,))]
        result = recursive_refine(stages, None, examples=(("I", 2),))
        self.assertEqual((result.candidate, result.examples), (2, (("I", 2),)))
        with self.assertRaisesRegex(ValueError, "invalid_examples"):
            recursive_refine(stages, None, examples=(("unknown", 2),))
        with self.assertRaisesRegex(ValueError, "invalid_invariant"):
            recursive_refine(stages + stages, None)
