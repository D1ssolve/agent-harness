"""Finite counterexample-guided search. Only trusted operator code supplies callbacks."""
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from itertools import islice


@dataclass(frozen=True)
class Result:
    status: str
    candidate: object
    examples: tuple
    attempts: int


def refine(candidates, accepts, refute, *, examples=(), limit=32):
    """refute returns a concrete failing input or None. Inconclusive checks must raise."""
    if type(limit) is not int or limit < 1:
        raise ValueError("invalid_limit")
    examples = tuple(examples)
    attempts = 0
    for attempts, candidate in enumerate(islice(candidates, limit), 1):
        if not all(accepts(candidate, x) for x in examples):
            continue
        witness = refute(candidate)
        if witness is None:
            return Result("accepted", candidate, examples, attempts)
        if accepts(candidate, witness):
            raise ValueError("invalid_counterexample")
        examples += (witness,)
    return Result("budget" if attempts == limit else "exhausted", None, examples, attempts)


@dataclass(frozen=True)
class Invariant:
    """Trusted, pure checks over one candidate representation.

    refute(candidate) returns a failing input or None after a complete check.
    It must raise for inconclusive evidence; accepts(candidate, input) returns
    a real Boolean. Neither callback may mutate the candidate or examples.
    """
    id: str
    accepts: Callable[[object, object], bool]
    refute: Callable[[object], object | None]


@dataclass(frozen=True)
class Stage:
    """Propose a finite stream of successors and introduce required invariants."""
    propose: Callable[[object], Iterable[object]]
    invariants: tuple[Invariant, ...]


def recursive_refine(stages, seed, *, examples=(), limit=32):
    """Depth-first bounded counterexample-guided search, preserving invariants.

    At a deeper stage, replay learned examples and refute against *every*
    invariant introduced so far. Only the final stage can accept globally.
    Backtracking shares one candidate budget and one counterexample bank.
    Results are only as good as the trusted callbacks; this is not arbitrary
    program synthesis or the managed Git controller's execution engine.
    """
    if type(limit) is not int or limit < 1:
        raise ValueError("invalid_limit")
    # Materialize no more than the cap plus one, even for an accidental
    # infinite iterable. The depth cap keeps recursive control bounded.
    stages = tuple(islice(stages, 33))
    if not 1 <= len(stages) <= 32:
        raise ValueError("invalid_stages")
    rules = {}
    prefixes = []
    for stage in stages:
        if (not isinstance(stage, Stage) or not callable(stage.propose)
                or not isinstance(stage.invariants, tuple) or not stage.invariants):
            raise ValueError("invalid_stage")
        for rule in stage.invariants:
            if (not isinstance(rule, Invariant) or not isinstance(rule.id, str)
                    or not rule.id.strip() or rule.id in rules or not callable(rule.accepts)
                    or not callable(rule.refute)):
                raise ValueError("invalid_invariant")
            rules[rule.id] = rule
        prefixes.append(tuple(rules.values()))
    bank = {key: [] for key in rules}
    witnesses = []
    for example in islice(examples, 1025):
        if (len(witnesses) == 1024 or not isinstance(example, (tuple, list)) or len(example) != 2
                or not isinstance(example[0], str) or example[0] not in bank or example[1] is None):
            raise ValueError("invalid_examples")
        key, witness = example
        bank[key].append(witness)
        witnesses.append((key, witness))
    attempts = 0

    def accepted_example(rule, candidate, witness):
        outcome = rule.accepts(candidate, witness)
        if type(outcome) is not bool:
            raise ValueError("inconclusive_example")
        return outcome

    def passes(candidate, active):
        # Recheck all old and new learned witnesses before new oracle calls.
        if not all(accepted_example(rule, candidate, witness)
                   for rule in active for witness in bank[rule.id]):
            return False
        for rule in active:
            witness = rule.refute(candidate)
            if witness is not None:
                if accepted_example(rule, candidate, witness):
                    raise ValueError("invalid_counterexample")
                bank[rule.id].append(witness)
                witnesses.append((rule.id, witness))
                return False
        return True

    def visit(depth, parent):
        nonlocal attempts
        proposals = iter(stages[depth].propose(parent))
        # Do not pull or generate even one more candidate after budget expiry.
        while attempts < limit:
            try:
                candidate = next(proposals)
            except StopIteration:
                break
            attempts += 1
            if not passes(candidate, prefixes[depth]):
                continue
            if depth + 1 == len(stages):
                return True, candidate
            found, result = visit(depth + 1, candidate) if attempts < limit else (False, None)
            if found:
                return True, result
        return False, None

    found, candidate = visit(0, seed)
    return Result("accepted" if found else "budget" if attempts == limit else "exhausted",
                  candidate, tuple(witnesses), attempts)
