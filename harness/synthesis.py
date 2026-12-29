"""Finite counterexample-guided search. Only trusted operator code supplies callbacks."""
from dataclasses import dataclass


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
    index = -1
    for index, candidate in enumerate(candidates):
        if index >= limit:
            return Result("budget", None, examples, index)
        if not all(accepts(candidate, x) for x in examples):
            continue
        witness = refute(candidate)
        if witness is None:
            return Result("accepted", candidate, examples, index + 1)
        if accepts(candidate, witness):
            raise ValueError("invalid_counterexample")
        examples += (witness,)
    return Result("exhausted", None, examples, index + 1)
