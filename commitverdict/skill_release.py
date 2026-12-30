"""Operator-only eligibility, activation and rollback of one staged SKILL.md.

This module is a Python API only: no CLI, no default home or store, no hooks,
no automatic promotion and nothing that touches a shared skill directory on its
own. The operator passes every location explicitly:

    skill_root  absolute path of a managed POSIX skill root; the active file is
                <skill_root>/<slug>/SKILL.md and must already exist.
    store       absolute path of the commitverdict.skill_versions snapshot store that
                holds the registered base -> candidate pair. It must be the
                reserved archive child of skill_root or entirely separate.

Evidence. A release is gated on a live-pair receipt: the exact bytes a trusted
evaluator returned, pinned by the operator with a SHA-256 they obtained directly
from that evaluator, plus a separately pinned plan digest. The checksum binds
the bytes to the operator's pin; it is NOT proof that the evidence is live or
independent. Only pin a receipt obtained directly from a trusted evaluator.
Offline synthetic reports (commitverdict.skill_trial) are always rejected, and a unit
test fixture passing this gate proves nothing about a real eligible release.

Receipt schema (JSON object, UTF-8, at most 64 KiB, no duplicate keys, no
fields beyond these):

    {"schema": 1, "mode": "live-paired", "verification": "independent",
     "slug": SLUG, "base": SHA256, "candidate": SHA256, "plan": SHA256,
     "arms": {"base":      {"snapshot": SHA256, "plan": SHA256,
                            "status": "terminal", "cases": CASES},
              "candidate": {... same shape ...}}}

    CASES holds exactly the skill_trial.CONTROLS case ids, each mapping exactly
    its two checks ("request_id reused"/"run_id reused" for a retry that must
    keep ids, "request_id distinct"/"run_id distinct" otherwise) to a JSON
    boolean: the independently verified terminal outcome of that check.

Eligibility is computed from per-check transitions, never from counts or a
supplied verdict: at least one base False -> candidate True, no True -> False,
and the candidate passes every required check.

Writer model. Activation and rollback take an exclusive, non-blocking flock on
the pinned <slug> directory. That lock is cooperative: it only excludes other
callers of this module. Every write happens through pinned directory fds with
no-follow opens: the new bytes are staged and fsynced in the same directory,
then the active file and archive are re-read and the directory identity is
rechecked right before an atomic rename. The recheck detects drift that is
observable at that moment; it cannot prevent a non-cooperating writer from
changing the file between the recheck and the rename, so the operator must
ensure all writers of the managed root are cooperative or excluded.

Release marker. Before the replace, activation durably writes an immutable
<store>/<slug>/releases/<base>-<candidate>-<authorization-sha256>.json. It records that the
operator authorized this exact release; it is not proof the candidate was
applied. Rollback requires that marker, requires the active file to equal the
exact candidate bytes, and restores the exact archived base; any drift is
rejected rather than overwritten. Rollback leaves the marker in place.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import secrets
import stat
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from commitverdict import skill_trial, skill_versions

SCHEMA = 1
MODE = "live-paired"
VERIFICATION = "independent"
STATUS = "terminal"
MAX_RECEIPT_BYTES = 64 * 1024
ACTIVE = "SKILL.md"
ELIGIBILITY_NOTE = (
    "eligible on the pinned receipt's contents only; the operator vouches that it came directly "
    "from a trusted live evaluator"
)
MARKER_NOTE = "records operator authorization of this release; not proof that it was applied"

_RELEASES = "releases"
_CORRUPT_MARKER = "release marker is corrupt"
_TOP_KEYS = ("schema", "mode", "verification", "slug", "base", "candidate", "plan", "arms")
_ARM_KEYS = ("snapshot", "plan", "status", "cases")
_ARMS = ("base", "candidate")
_REQUIRED: dict[str, tuple[str, ...]] = {
    case.case_id: tuple(
        f"{field} {'reused' if case.expect_same_ids else 'distinct'}" for field in ("request_id", "run_id")
    )
    for case in skill_trial.CONTROLS
}


class ReleaseError(Exception):
    """Rejected release input or state; fixed messages that never embed paths or file content."""


@dataclass(frozen=True)
class Eligibility:
    slug: str
    base: str
    candidate: str
    plan: str
    receipt: str
    improved: tuple[str, ...]  # "case_id/check" that went False -> True
    note: str = ELIGIBILITY_NOTE


@dataclass(frozen=True)
class Release:
    action: str  # "activated" or "rolled-back"
    slug: str
    base: str
    candidate: str
    plan: str
    receipt: str
    marker: str
    note: str = MARKER_NOTE


def check_eligibility(store: str, slug: str, receipt: bytes, *, receipt_sha256: str, plan_sha256: str) -> Eligibility:
    """Validate a pinned live-pair receipt for a registered pair; read-only."""
    with _translated():
        _check_path(store)
        return _eligibility(store, slug, receipt, receipt_sha256, plan_sha256)


def activate(
    skill_root: str, store: str, slug: str, receipt: bytes, *, receipt_sha256: str, plan_sha256: str
) -> Release:
    """Replace an active SKILL.md equal to the approved base with the approved candidate."""
    with _translated():
        _check_roots(skill_root, store)
        ok = _eligibility(store, slug, receipt, receipt_sha256, plan_sha256)
        name, marker = _marker(ok.slug, ok.base, ok.candidate, ok.plan, ok.receipt)
        store_fd = _open_store(store, slug)
        try:
            _replace_active(
                skill_root, slug, store_fd, ok.base, ok.candidate,
                "active skill does not match the approved base",
                lambda: _write_marker(store_fd, name, marker),
            )
        finally:
            os.close(store_fd)
        return Release("activated", ok.slug, ok.base, ok.candidate, ok.plan, ok.receipt, name)


def rollback(
    skill_root: str, store: str, slug: str, *, base: str, candidate: str, plan_sha256: str, receipt_sha256: str
) -> Release:
    """Restore the exact archived base over an active file equal to the released candidate."""
    with _translated():
        _check_roots(skill_root, store)
        skill_versions._check_slug(slug)
        if not all(_is_digest(value) for value in (base, candidate, plan_sha256, receipt_sha256)):
            raise ReleaseError("rollback pins must be SHA-256 hex digests")
        if (base, candidate) not in skill_versions.list_candidates(store, slug):
            raise ReleaseError("base and candidate are not a registered candidate pair")
        name, marker = _marker(slug, base, candidate, plan_sha256, receipt_sha256)
        store_fd = _open_store(store, slug)
        try:
            _check_marker(store_fd, name, marker)
            _replace_active(
                skill_root, slug, store_fd, candidate, base,
                "active skill does not match the released candidate; refusing to overwrite drift",
                lambda: _check_marker(store_fd, name, marker),
            )
        finally:
            os.close(store_fd)
        return Release("rolled-back", slug, base, candidate, plan_sha256, receipt_sha256, name)


@contextlib.contextmanager
def _translated() -> Iterator[None]:
    try:
        yield
    except skill_versions.StoreError as exc:
        raise ReleaseError(str(exc)) from None
    except OSError:
        raise ReleaseError("release filesystem operation failed; verify active bytes and marker before retrying") from None


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and skill_versions._DIGEST.fullmatch(value) is not None


def _check_path(path: object) -> None:
    if not isinstance(path, str) or not os.path.isabs(path):
        raise ReleaseError("skill root and store must be explicit absolute paths")


def _check_roots(skill_root: str, store: str) -> None:
    _check_path(skill_root)
    _check_path(store)
    root, archive = Path(os.path.realpath(skill_root)), Path(os.path.realpath(store))

    def identity(path: Path) -> tuple[int, int]:
        st = path.stat()
        return st.st_dev, st.st_ino

    try:
        # Compare identities, as differently-cased paths can alias on macOS.
        root_id, archive_id = identity(root), identity(archive)
        if root_id == archive_id or any(identity(parent) == archive_id for parent in root.parents):
            raise ReleaseError("skill root and store must not overlap")
        if any(identity(parent) == root_id for parent in archive.parents):
            if archive.name != "archive" or identity(archive.parent) != root_id:
                raise ReleaseError("nested store must be the reserved archive child of the skill root")
    except FileNotFoundError:
        raise ReleaseError("skill root or store not found") from None


def _eligibility(store: str, slug: str, receipt: object, receipt_sha256: str, plan_sha256: str) -> Eligibility:
    skill_versions._check_slug(slug)
    if not _is_digest(receipt_sha256) or not _is_digest(plan_sha256):
        raise ReleaseError("operator pins must be SHA-256 hex digests")
    if not isinstance(receipt, bytes):
        raise ReleaseError("receipt must be the exact bytes obtained from the evaluator")
    if len(receipt) > MAX_RECEIPT_BYTES:
        raise ReleaseError("receipt exceeds 64 KiB")
    if hashlib.sha256(receipt).hexdigest() != receipt_sha256:
        raise ReleaseError("receipt does not match the operator-pinned SHA-256")
    top, outcomes = _parse(receipt, slug, plan_sha256)
    improved = _transitions(outcomes)
    if (top["base"], top["candidate"]) not in skill_versions.list_candidates(store, slug):
        raise ReleaseError("base and candidate are not a registered candidate pair")
    return Eligibility(slug, top["base"], top["candidate"], top["plan"], receipt_sha256, improved)


def _reject_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise ReleaseError("receipt has a duplicate key")
        obj[key] = value
    return obj


def _reject_constant(_name: str) -> None:
    raise ReleaseError("receipt is not valid JSON")


def _fields(value: object, keys: object, what: str) -> dict:
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ReleaseError(f"{what} has missing or extra fields")
    return value


def _parse(data: bytes, slug: str, plan: str) -> tuple[dict, dict[tuple[str, str, str], bool]]:
    try:
        receipt = json.loads(
            data.decode("utf-8"), object_pairs_hook=_reject_duplicates, parse_constant=_reject_constant
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ReleaseError("receipt is not valid JSON") from None
    if isinstance(receipt, dict) and receipt.get("mode") == skill_trial.MODE:
        raise ReleaseError("offline synthetic evidence cannot authorize a release")
    top = _fields(receipt, _TOP_KEYS, "receipt")
    if type(top["schema"]) is not int or top["schema"] != SCHEMA:
        raise ReleaseError("unsupported receipt schema")
    if top["mode"] != MODE:
        raise ReleaseError("receipt mode must be live-paired")
    if top["verification"] != VERIFICATION:
        raise ReleaseError("receipt is not independently verified")
    if top["slug"] != slug:
        raise ReleaseError("receipt is for a different skill")
    for key in ("base", "candidate", "plan"):
        if not _is_digest(top[key]):
            raise ReleaseError(f"receipt {key} is not a SHA-256 hex digest")
    if top["plan"] != plan:
        raise ReleaseError("receipt plan does not match the operator-pinned plan")
    if top["base"] == top["candidate"]:
        raise ReleaseError("receipt base and candidate are identical")
    arms = _fields(top["arms"], _ARMS, "receipt arms")
    outcomes: dict[tuple[str, str, str], bool] = {}
    for arm in _ARMS:
        body = _fields(arms[arm], _ARM_KEYS, f"receipt {arm} arm")
        if body["snapshot"] != top[arm]:
            raise ReleaseError(f"receipt {arm} arm snapshot does not match the receipt {arm}")
        if body["plan"] != top["plan"]:
            raise ReleaseError(f"receipt {arm} arm plan does not match the receipt plan")
        if body["status"] != STATUS:
            raise ReleaseError(f"receipt {arm} arm outcome is not terminal")
        cases = _fields(body["cases"], _REQUIRED, f"receipt {arm} arm cases")
        for case_id, checks in _REQUIRED.items():
            results = _fields(cases[case_id], checks, f"receipt {arm} case {case_id}")
            for check in checks:
                if type(results[check]) is not bool:
                    raise ReleaseError(f"receipt {arm} case {case_id} outcome is not a boolean")
                outcomes[arm, case_id, check] = results[check]
    return top, outcomes


def _transitions(outcomes: dict[tuple[str, str, str], bool]) -> tuple[str, ...]:
    keys = [(case_id, check) for case_id, checks in _REQUIRED.items() for check in checks]
    gained = tuple(f"{c}/{k}" for c, k in keys if not outcomes["base", c, k] and outcomes["candidate", c, k])
    lost = tuple(f"{c}/{k}" for c, k in keys if outcomes["base", c, k] and not outcomes["candidate", c, k])
    if lost:
        raise ReleaseError("candidate regresses: " + ", ".join(lost))
    if not all(outcomes["candidate", c, k] for c, k in keys):
        raise ReleaseError("candidate fails a required check")
    if not gained:
        raise ReleaseError("candidate shows no False->True improvement")
    return gained


def _marker(slug: str, base: str, candidate: str, plan: str, receipt: str) -> tuple[str, bytes]:
    record = {
        "schema": 1, "kind": "authorization", "note": MARKER_NOTE,
        "slug": slug, "base": base, "candidate": candidate, "plan": plan, "receipt": receipt,
    }
    data = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
    return f"{base}-{candidate}-{hashlib.sha256(data).hexdigest()}.json", data


def _write_marker(store_fd: int, name: str, data: bytes) -> None:
    releases = skill_versions._open_dir(_RELEASES, store_fd, True, "releases directory")
    try:
        os.fsync(store_fd)
        if not skill_versions._publish(releases, name, data):
            if skill_versions._read_regular(name, releases, _CORRUPT_MARKER) != data:
                raise ReleaseError(_CORRUPT_MARKER)
    finally:
        os.close(releases)


def _check_marker(store_fd: int, name: str, data: bytes) -> None:
    releases = skill_versions._open_dir(_RELEASES, store_fd, False, "releases directory")
    if releases is None:
        raise ReleaseError("no matching release marker")
    try:
        try:
            stored = skill_versions._read_regular(name, releases, _CORRUPT_MARKER)
        except FileNotFoundError:
            raise ReleaseError("no matching release marker") from None
        if stored != data:
            raise ReleaseError(_CORRUPT_MARKER)
    finally:
        os.close(releases)


def _open_store(store: str, slug: str) -> int:
    fd = skill_versions._open_skill(store, slug, create=False)
    if fd is None:
        raise ReleaseError("version not found")
    return fd


def _lock(dir_fd: int) -> None:
    try:
        fcntl.flock(dir_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise ReleaseError("release lock is held by another writer") from None


def _check_active(skill_fd: int, store_fd: int, digest: str, drift: str) -> int:
    """Raise unless the active file equals the archived version digest; return its permission bits."""
    expected = skill_versions._read_known_version(store_fd, digest)
    try:
        data = skill_versions._read_regular(ACTIVE, skill_fd, "active skill must be a regular file, not a symlink")
    except FileNotFoundError:
        raise ReleaseError("active skill not found") from None
    if data != expected:
        raise ReleaseError(drift)
    return stat.S_IMODE(os.stat(ACTIVE, dir_fd=skill_fd, follow_symlinks=False).st_mode)


def _check_pinned(root_path: str, root_fd: int, slug: str, skill_fd: int) -> None:
    try:
        current = (os.stat(root_path, follow_symlinks=False), os.stat(slug, dir_fd=root_fd, follow_symlinks=False))
    except FileNotFoundError:
        raise ReleaseError("skill directory moved during release") from None
    for now, fd in zip(current, (root_fd, skill_fd)):
        pinned = os.fstat(fd)
        if (now.st_dev, now.st_ino) != (pinned.st_dev, pinned.st_ino):
            raise ReleaseError("skill directory moved during release")


def _stage(skill_fd: int, data: bytes, mode: int) -> str:
    name = f".{ACTIVE}.release-{secrets.token_hex(16)}"
    fd = os.open(name, skill_versions._TMP_FLAGS, 0o600, dir_fd=skill_fd)
    try:
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fchmod(fd, mode)
            os.fsync(fd)
        finally:
            os.close(fd)
    except BaseException:
        os.unlink(name, dir_fd=skill_fd)
        raise
    return name


def _replace_active(
    skill_root: str, slug: str, store_fd: int, old: str, new: str, drift: str, before_replace: Callable[[], None]
) -> None:
    root_path = skill_root.rstrip("/") or "/"
    root_fd = skill_versions._open_dir(root_path, None, False, "skill root")
    if root_fd is None:
        raise ReleaseError("skill root not found")
    try:
        skill_fd = skill_versions._open_dir(slug, root_fd, False, "skill directory")
        if skill_fd is None:
            raise ReleaseError("skill directory not found")
        try:
            _lock(skill_fd)
            new_bytes = skill_versions._read_known_version(store_fd, new)
            mode = _check_active(skill_fd, store_fd, old, drift)
            tmp: str | None = _stage(skill_fd, new_bytes, mode)
            try:
                before_replace()
                _check_active(skill_fd, store_fd, old, drift)
                skill_versions._read_known_version(store_fd, new)
                _check_pinned(root_path, root_fd, slug, skill_fd)
                os.rename(tmp, ACTIVE, src_dir_fd=skill_fd, dst_dir_fd=skill_fd)
                tmp = None
                os.fsync(skill_fd)
            finally:
                if tmp is not None:
                    os.unlink(tmp, dir_fd=skill_fd)
        finally:
            os.close(skill_fd)
    finally:
        os.close(root_fd)
