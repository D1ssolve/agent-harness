"""Finite counterexample-guided search. Only trusted operator code supplies callbacks."""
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
