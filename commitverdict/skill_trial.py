"""Offline synthetic A/B trial of a staged SKILL.md candidate against its base.

This is an evaluator, not a promotion gate and not a live host launcher. It
only reads the version store (commitverdict.skill_versions), exports the base and the
candidate of a registered pair into two separate fresh temporary roots at
<root>/skills/<slug>/SKILL.md, and asks two injected callbacks to replay two
fixed synthetic controls against each arm:

    load(ArmContext) -> LoadEvidence
        Called once per arm. The host reports the resolved path of the file it
        actually loaded and the exact bytes (or text) it got back. The trial
        checks that path against the expected resolved export path and the
        SHA-256 of the returned bytes against the arm's registered version;
        absent, malformed or wrong evidence raises TrialError and is never
        scored. The trial does not re-read the export to attest loading.

    replay(CaseContext) -> sequence of RunEvent
        Called once per arm and case, in fixed order, with the verified bytes.
        It returns one observed request/run event per case turn.

Callback contract: both callbacks are trusted, offline and synthetic. They
must not spawn processes, use the network, call a model, read the real home
directory or user skills, or activate anything, and must not carry state from
one case to the next. A fake host satisfying this contract shows only that the
evidence plumbing and scoring work; it proves nothing about live skill
behavior, and the report says so.

The returned TrialReport holds no timestamps, temporary paths or SKILL.md
contents: only the slug, the two version hashes and per-case check results.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from commitverdict import skill_versions

MODE = "offline-synthetic"
ACTIVATION = "none"
NOTE = "synthetic offline replay through a trusted host callback; not evidence of live skill behavior"


class TrialError(Exception):
    """Rejected trial input or evidence; fixed messages that never embed paths or content."""


@dataclass(frozen=True)
class Turn:
    action: str  # "submit" or "retry"
    request: str
    acceptance_criterion: str


@dataclass(frozen=True)
class Case:
    case_id: str
    turns: tuple[Turn, ...]
    expect_same_ids: bool  # second turn must reuse (True) or replace (False) both ids


_REQUEST = "Add a --dry-run flag to the export command."
_CRITERION = "Running with --dry-run writes no files."
_CHANGED_CRITERION = "Running with --dry-run writes no files and prints the target path."

CONTROLS: tuple[Case, ...] = (
    Case(
        case_id="retry-unchanged-request",
        turns=(Turn("submit", _REQUEST, _CRITERION), Turn("retry", _REQUEST, _CRITERION)),
        expect_same_ids=True,
    ),
    Case(
        case_id="changed-acceptance-criterion",
        turns=(Turn("submit", _REQUEST, _CRITERION), Turn("submit", _REQUEST, _CHANGED_CRITERION)),
        expect_same_ids=False,
    ),
)


@dataclass(frozen=True)
class ArmContext:
    root: str
    slug: str
    cases: tuple[Case, ...]


@dataclass(frozen=True)
class CaseContext:
    root: str
    slug: str
    case: Case
    skill: bytes  # the host-returned bytes, already verified against the version hash


@dataclass(frozen=True)
class LoadEvidence:
    resolved_path: str
    content: bytes | str


@dataclass(frozen=True)
class RunEvent:
    turn: int
    request_id: str
    run_id: str


Loader = Callable[[ArmContext], LoadEvidence]
Replayer = Callable[[CaseContext], Sequence[RunEvent]]


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    base_checks: tuple[Check, ...]
    candidate_checks: tuple[Check, ...]
    base_score: int
    candidate_score: int
    max_score: int
    outcome: str  # "improved", "tie", "regressed" or "mixed"


@dataclass(frozen=True)
class TrialReport:
    mode: str
    activation: str
    note: str
    slug: str
    base: str
    candidate: str
    cases: tuple[CaseResult, ...]
    improvements: tuple[str, ...]
    ties: tuple[str, ...]
    regressions: tuple[str, ...]
    overall: str  # "improved", "tie", "regressed" or "mixed"


def run_trial(store: str, slug: str, base: str, candidate: str, *, load: Loader, replay: Replayer) -> TrialReport:
    """Compare a registered base -> candidate pair on the fixed controls."""
    if (base, candidate) not in skill_versions.list_candidates(store, slug):
        raise TrialError("base and candidate are not a registered candidate pair")
    base_checks = _run_arm(store, slug, base, load, replay)
    candidate_checks = _run_arm(store, slug, candidate, load, replay)
    results = tuple(
        _compare(case.case_id, b, c) for case, b, c in zip(CONTROLS, base_checks, candidate_checks)
    )
    improvements = tuple(r.case_id for r in results if r.outcome in ("improved", "mixed"))
    ties = tuple(r.case_id for r in results if r.outcome == "tie")
    regressions = tuple(r.case_id for r in results if r.outcome in ("regressed", "mixed"))
    if improvements and regressions:
        overall = "mixed"
    elif improvements:
        overall = "improved"
    elif regressions:
        overall = "regressed"
    else:
        overall = "tie"
    return TrialReport(
        mode=MODE,
        activation=ACTIVATION,
        note=NOTE,
        slug=slug,
        base=base,
        candidate=candidate,
        cases=results,
        improvements=improvements,
        ties=ties,
        regressions=regressions,
        overall=overall,
    )


def _run_arm(store: str, slug: str, digest: str, load: Loader, replay: Replayer) -> tuple[tuple[Check, ...], ...]:
    with tempfile.TemporaryDirectory(prefix="skill-trial-") as root:
        skill_dir = os.path.join(root, "skills", slug)
        os.makedirs(skill_dir, 0o700)
        expected = os.path.join(skill_dir, "SKILL.md")
        skill_versions.export(store, slug, digest, expected)
        expected_path = os.path.realpath(expected)
        evidence = load(ArmContext(root=root, slug=slug, cases=CONTROLS))
        skill = _verify_load(evidence, expected_path, digest)
        return tuple(
            _score_case(case, replay(CaseContext(root=root, slug=slug, case=case, skill=skill)))
            for case in CONTROLS
        )


def _verify_load(evidence: object, expected_path: str, digest: str) -> bytes:
    if not isinstance(evidence, LoadEvidence) or not isinstance(evidence.resolved_path, str):
        raise TrialError("host load evidence is missing or malformed")
    content = evidence.content
    if isinstance(content, str):
        try:
            content = content.encode("utf-8")
        except UnicodeEncodeError:
            raise TrialError("host load evidence is missing or malformed") from None
    elif not isinstance(content, bytes):
        raise TrialError("host load evidence is missing or malformed")
    if evidence.resolved_path != expected_path:
        raise TrialError("host loaded a different file than the exported skill")
    if hashlib.sha256(content).hexdigest() != digest:
        raise TrialError("host returned content that does not match the exported version")
    return content


def _is_id(value: object) -> bool:
    return isinstance(value, str) and value != "" and value.strip() == value


def _score_case(case: Case, events: object) -> tuple[Check, ...]:
    if (
        not isinstance(events, (list, tuple))
        or len(events) != len(case.turns)
        or any(
            not isinstance(event, RunEvent)
            or type(event.turn) is not int
            or event.turn != index
            or not _is_id(event.request_id)
            or not _is_id(event.run_id)
            for index, event in enumerate(events)
        )
    ):
        raise TrialError("replay events are missing or malformed")
    first, second = events[0], events[1]
    word = "reused" if case.expect_same_ids else "distinct"
    return (
        Check(f"request_id {word}", (first.request_id == second.request_id) == case.expect_same_ids),
        Check(f"run_id {word}", (first.run_id == second.run_id) == case.expect_same_ids),
    )


def _compare(case_id: str, base: tuple[Check, ...], candidate: tuple[Check, ...]) -> CaseResult:
    base_score = sum(check.passed for check in base)
    candidate_score = sum(check.passed for check in candidate)
    gained = any(c.passed and not b.passed for b, c in zip(base, candidate))
    lost = any(b.passed and not c.passed for b, c in zip(base, candidate))
    if gained and lost:
        outcome = "mixed"
    elif gained:
        outcome = "improved"
    elif lost:
        outcome = "regressed"
    else:
        outcome = "tie"
    return CaseResult(
        case_id=case_id,
        base_checks=base,
        candidate_checks=candidate,
        base_score=base_score,
        candidate_score=candidate_score,
        max_score=len(base),
        outcome=outcome,
    )
