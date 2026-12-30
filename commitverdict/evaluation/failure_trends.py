"""Summarize failures that recur across distinct terminal runs of an MCP control directory.

Reads only bounded DIR/runs/<uuid>/run/state.json snapshots without following symlinks and never
writes. Output carries allowlisted signatures and counts only: no paths, run ids, task or prompt
text, diagnostics, feedback, rollback reasons or candidate content.
"""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import stat

MAX_RUN_ENTRIES = 2048
MAX_STATE_BYTES = 1 << 20
MAX_ATTEMPTS = 256
MAX_CHECKS = 256
POLICY_SHA256 = re.compile(r"[0-9a-f]{64}")
DECISIONS = frozenset({"accepted", "exhausted", "failed", "cancelled"})
PHASES = frozenset({"executor", "gate", "review", "candidate", "controller"})
CHECK_ROLES = frozenset({"gate", "review"})
CHECK_ID = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
RUN_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# Legacy receipts only record results; these are the ones known to mean the stage failed.
FAILED_RESULT = re.compile(r"exit_[1-9][0-9]{0,3}|timeout|error|fail(?:ed)?")
# Known worker, receipt and native codes; None files the code under the stage that failed, anything
# else is a separate bucket so provider and RPC failures never mix with gate failures. Unlisted codes,
# including generic exit_N, are reported as "unknown" and never echoed.
CODE_BUCKETS = {
    "invalid_response_json": None, "invalid_response_shape": None, "source_fragment_not_unique": None,
    "source_changed": None, "result_not_recorded": None, "scope_violation": None, "proposal_missing": None,
    "proposal_rejected": None, "unsupported_file_type": None, "unknown": None,
    "provider_auth_required": "provider_auth", "provider_auth": "provider_auth",
    "provider_quota": "provider", "provider_rate_limit": "provider", "provider_network": "provider",
    "provider_context_limit": "provider", "provider_invalid_request": "provider",
    "provider_provider_unavailable": "provider",
    "rpc_eof": "infrastructure", "rpc_deadline": "infrastructure",
}
SKIP_REASONS = ("active", "duplicate", "invalid", "missing", "oversize", "rejected")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class TrendError(Exception):
    pass


def _member(value, allowed) -> bool:
    return isinstance(value, str) and value in allowed


def _signature(stage: str, code, check) -> tuple:
    code = code if _member(code, CODE_BUCKETS) else "unknown"
    if stage not in CHECK_ROLES:
        check = None
    elif check is not None and not (isinstance(check, str) and CHECK_ID.fullmatch(check)):
        check = "unrecognized"
    return CODE_BUCKETS[code] or stage, stage, check, code


def _legacy_failure(entry: dict, native: bool) -> str | None:
    result = entry.get("result")
    if not (isinstance(result, str) and FAILED_RESULT.fullmatch(result)):
        return None
    diagnostic = entry.get("native_diagnostic")
    code = diagnostic.get("code") if native and isinstance(diagnostic, dict) else None
    return code if _member(code, CODE_BUCKETS) else "unknown"


def _attempt_signature(attempt: dict) -> tuple | None:
    failure = attempt.get("failure")
    if failure is not None:
        if not isinstance(failure, dict) or not _member(failure.get("phase"), PHASES):
            raise ValueError("malformed failure")
        return _signature(failure["phase"], failure.get("code"), failure.get("check"))
    executor, checks = attempt.get("executor"), attempt.get("checks", [])
    if not isinstance(executor, dict) or not isinstance(checks, list) or len(checks) > MAX_CHECKS:
        raise ValueError("malformed attempt")
    if (code := _legacy_failure(executor, native=True)) is not None:
        return _signature("executor", code, None)
    for check in checks:
        if not isinstance(check, dict):
            raise ValueError("malformed check")
        if (_member(check.get("role"), CHECK_ROLES)
                and (code := _legacy_failure(check, native=check["role"] == "review"))):
            return _signature(check["role"], code, check.get("name"))
    return None


def _run_signatures(state) -> set | None:
    """Return one run's distinct failure signatures, or None while the run is not terminal."""
    if not isinstance(state, dict) or not isinstance(state.get("status"), str):
        raise ValueError("state has no status")
    if state["status"] not in DECISIONS:
        return None
    receipt = state.get("verification_receipt")
    if not isinstance(receipt, dict) or receipt.get("decision") != state["status"]:
        raise ValueError("status does not match the receipt decision")
    version = receipt.get("version", 1)
    attempts = receipt.get("attempts")
    if (type(version) is not int or version not in (1, 2) or not isinstance(attempts, list) or len(attempts) > MAX_ATTEMPTS
            or not all(isinstance(attempt, dict) for attempt in attempts)):
        raise ValueError("malformed receipt")
    return {sig for attempt in attempts if (sig := _attempt_signature(attempt)) is not None}


def _read_state(runs_fd: int, name: str) -> tuple[str | None, bytes | None]:
    """Read one run's state.json through no-follow descriptors; return (skip reason, data)."""
    fds = []
    try:
        fds.append(os.open(name, _DIR_FLAGS, dir_fd=runs_fd))
        fds.append(os.open("run", _DIR_FLAGS, dir_fd=fds[-1]))
        fds.append(os.open("state.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fds[-1]))
        info = os.fstat(fds[-1])
        if not stat.S_ISREG(info.st_mode):
            return "rejected", None
        if info.st_size > MAX_STATE_BYTES:
            return "oversize", None
        with open(fds[-1], "rb", closefd=False) as handle:
            data = handle.read(MAX_STATE_BYTES + 1)
        return ("oversize", None) if len(data) > MAX_STATE_BYTES else (None, data)
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "rejected", None
    finally:
        for fd in reversed(fds):
            os.close(fd)


def _open_runs(control: Path) -> int:
    try:
        control_fd = os.open(control, _DIR_FLAGS)
    except OSError:
        raise TrendError("control directory is missing or not a real directory") from None
    try:
        return os.open("runs", _DIR_FLAGS, dir_fd=control_fd)
    except OSError:
        raise TrendError("control directory has no real runs directory") from None
    finally:
        os.close(control_fd)


def _run_names(runs_fd: int) -> list[str]:
    names = []
    try:
        with os.scandir(runs_fd) as entries:
            for entry in entries:
                names.append(entry.name)
                if len(names) > MAX_RUN_ENTRIES:
                    raise TrendError(f"control runs directory has more than {MAX_RUN_ENTRIES} entries")
    except OSError:
        raise TrendError("control runs directory could not be listed") from None
    return sorted(names)


def summarize(control: Path, *, policy_sha256: str | None = None) -> dict:
    if policy_sha256 is not None and not (isinstance(policy_sha256, str) and POLICY_SHA256.fullmatch(policy_sha256)):
        raise TrendError("invalid policy digest")
    runs_fd = _open_runs(Path(control))
    skipped = dict.fromkeys(SKIP_REASONS, 0)
    if policy_sha256 is not None:
        skipped["out_of_scope"] = 0
    counts, seen, considered = Counter(), set(), 0
    try:
        for name in _run_names(runs_fd):
            if not RUN_ID.fullmatch(name):
                skipped["rejected"] += 1
                continue
            reason, data = _read_state(runs_fd, name)
            if reason is not None:
                skipped[reason] += 1
                continue
            digest = hashlib.sha256(data).digest()
            if digest in seen:
                skipped["duplicate"] += 1
                continue
            seen.add(digest)
            try:
                state = json.loads(data)
                signatures = _run_signatures(state)
                if (signatures is not None and policy_sha256 is not None
                        and state["verification_receipt"].get("policy_sha256") != policy_sha256):
                    skipped["out_of_scope"] += 1
                    continue
            except (ValueError, RecursionError):
                skipped["invalid"] += 1
                continue
            if signatures is None:
                skipped["active"] += 1
                continue
            considered += 1
            counts.update(signatures)
    finally:
        os.close(runs_fd)
    recurring = sorted(((runs, sig) for sig, runs in counts.items() if runs >= 2),
                       key=lambda row: (-row[0], row[1][0], row[1][1], row[1][2] or "", row[1][3]))
    return {"version": 1, "runs_considered": considered, "skipped": skipped,
            "recurring": [{"bucket": bucket, "stage": stage, "check": check, "reason": reason, "runs": runs}
                          for runs, (bucket, stage, check, reason) in recurring]}
