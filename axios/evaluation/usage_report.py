"""Present scoped usage evidence without joining unrelated Hermes and controller calls."""
import json
import math
import os
import sqlite3
import stat
import uuid
from hashlib import sha256
from contextlib import closing

_CONTROLLER = ("executor", "review")
_HERMES = ("direct", "aux_turn", "aux_background", "background_review")
_TOKENS = {"input": "prompt_tokens", "output": "output_tokens", "total": "total_tokens"}
_LIMIT_REASONS = frozenset(("cost_budget", "cost_unknown", "time_budget",
    "hermes_budget_exhausted", "hermes_budget_usage_unknown", "hermes_budget_limit_mismatch",
    "hermes_budget_unavailable",
    *(f"{reason}/{role}" for reason in ("token_budget", "token_unknown") for role in _CONTROLLER)))
_MAX_RECEIPT = 8 * 1024 * 1024


def _count(value):
    return value if type(value) is int and 0 <= value < 2**63 else None


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _coverage(expected, measured, value, *, subtotal=False):
    if expected is None or measured is None or measured > expected:
        return {"status": "unknown", "measured": None, "total": None}
    status = ("not_observed" if expected == 0 else "unknown" if measured == 0
              else "partial" if measured < expected else "complete" if value is not None else "unknown")
    result = {"status": status, "measured": measured,
              "total": value if status == "complete" else None}
    if status == "partial" and subtotal:
        result["known_subtotal"] = value
    return result


def _receipt_report(path):
    scope = {"scope": "one_verification_receipt", "status": "not_provided"}
    if path is None:
        return scope
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError
            raw = stream.read(_MAX_RECEIPT + 1)
        if len(raw) > _MAX_RECEIPT:
            raise ValueError
        data = _mapping(json.loads(raw))
        receipt = _mapping(data.get("verification_receipt")) if "verification_receipt" in data else data
        if type(receipt.get("version")) is not int or receipt["version"] not in (1, 2):
            raise ValueError
    except (OSError, ValueError, RecursionError):
        return {**scope, "status": "unavailable"}
    metering = _mapping(receipt.get("metering_by_role"))
    limits = _mapping(receipt.get("max_tokens_by_role"))
    contract = _mapping(_mapping(receipt.get("task_contract")).get("budget"))
    maximum_cost = contract.get("max_cost_usd")
    reason = receipt.get("reason")
    decision = receipt.get("decision")
    roles = {}
    for role in _CONTROLLER:
        item = _mapping(metering.get(role))
        n = _count(item.get("dispatches"))
        counts = _mapping(item.get("token_reports"))
        usage = _mapping(item.get("usage"))
        cost = item.get("cost")
        roles[role] = {
            "observed_dispatches": n,
            "next_dispatch_token_limit": _count(limits.get(role)),
            "tokens": {dst: _coverage(n, _count(counts.get(src)), _count(usage.get(src)))
                       for src, dst in _TOKENS.items()},
            "reported_cost_usd": _coverage(n, _count(item.get("cost_reports")),
                                          cost if type(cost) in (int, float)
                                          and 0 <= cost < 10**15 and math.isfinite(cost) else None),
        }
    return {**scope, "status": "available" if metering else "legacy_no_role_metering",
            "roles": roles,
            "decision": decision if decision in ("accepted", "exhausted", "failed", "cancelled") else None,
            "budget_stop": reason if isinstance(reason, str) and reason in _LIMIT_REASONS else None,
            "shared_hermes_token_limit": _count(receipt.get("shared_hermes_token_limit")),
            "next_dispatch_cost_limit_usd": maximum_cost if type(maximum_cost) in (int, float)
            and 0 <= maximum_cost < 10**15 and math.isfinite(maximum_cost) else None}


def _hermes_report(path):
    scope = {"scope": "entire_hermes_ledger_not_attributed_to_run", "status": "not_provided",
             "budgets_enforced_by_report": False}
    if path is None:
        return scope
    counts = {role: [0, 0, 0] for role in _HERMES}
    fields = tuple(_TOKENS.values())
    measured = {role: dict.fromkeys(fields, 0) for role in _HERMES}
    totals = {role: dict.fromkeys(fields, 0) for role in _HERMES}
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            query = ("SELECT role, pre, post, prompt_tokens, output_tokens, total_tokens "
                     "FROM usage WHERE role IN ('direct', 'aux_turn', 'aux_background', 'background_review')")
            # Read a single snapshot. Python accumulation does not overflow SQLite SUM's int64.
            for role, pre, post, *values in db.execute(query):
                n = counts[role]
                n[0] += 1
                n[1] += pre == 1
                n[2] += post == 1
                for field, value in zip(fields, values):
                    if post == 1 and _count(value) is not None:
                        measured[role][field] += 1
                        totals[role][field] += value
    except (OSError, sqlite3.Error, ValueError):
        return {**scope, "status": "unavailable"}
    return {**scope, "status": "available", "roles": {
        role: {"observed_records": counts[role][0], "starts_seen": counts[role][1],
               "finishes_seen": counts[role][2],
               "tokens": {field: _coverage(counts[role][0], measured[role][field], totals[role][field],
                                           subtotal=True) for field in fields}} for role in _HERMES}}


def _launch_usage(path, run):
    """Count only causal main requests, and leave multi-run turns unallocated."""
    scope = {"scope": "observed_hermes_launch_requests_only", "status": "unavailable",
             "is_total_run_cost": False}
    if path is None:
        return {**scope, "status": "ledger_not_provided"}
    try:
        if path.is_symlink() or not path.is_file():
            return scope
        run = str(uuid.UUID(run))
        key = sha256(("omo-cause/v1\0" + json.dumps(["run", run])).encode()).hexdigest()
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            schema = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"usage_origin", "usage_launch"} <= schema:
                return {**scope, "status": "legacy_no_links"}
            if "usage" not in schema:
                usage_join = ""
                metrics = "NULL, NULL, NULL"
            else:
                usage_join = "LEFT JOIN usage AS u ON u.key = l.usage_key AND u.role = 'direct' AND u.post = 1"
                metrics = "u.prompt_tokens, u.output_tokens, u.total_tokens"
            query = (
                "SELECT DISTINCT l.turn_key, l.usage_key, "
                "EXISTS (SELECT 1 FROM usage_launch s WHERE s.turn_key=l.turn_key AND s.run_key<>l.run_key), "
                "EXISTS (SELECT 1 FROM usage_origin o WHERE o.usage_key=l.usage_key AND o.turn_key=l.turn_key), "
                "EXISTS (SELECT 1 FROM usage_origin o WHERE o.usage_key=l.usage_key AND o.turn_key<>l.turn_key), "
                + metrics + " FROM usage_launch l " + usage_join + " WHERE l.run_key = ?"
            )
            seen, shared = set(), set()
            counts = dict.fromkeys(_TOKENS.values(), 0)
            totals = dict.fromkeys(_TOKENS.values(), 0)
            for turn, api, multi, observed, collision, *values in db.execute(query, (key,)):
                if multi or collision:
                    shared.add(turn)
                    continue
                seen.add(api)
                if not observed:
                    continue
                for field, value in zip(counts, values):
                    if _count(value) is not None:
                        counts[field] += 1
                        totals[field] += value
    except (OSError, sqlite3.Error, ValueError):
        return scope
    return {**scope, "status": "available" if seen or shared else "no_observed_launch",
            "observed_unshared_requests": len(seen), "unallocated_turns": len(shared),
            "tokens": {k: _coverage(len(seen), counts[k], totals[k], subtotal=True) for k in counts}}


def build_report(*, receipt=None, hermes_ledger=None, run_id=None):
    """Read only the inputs named by the operator; no prompts or raw identifiers are emitted."""
    report = {"version": 1, "controller": _receipt_report(receipt), "hermes": _hermes_report(hermes_ledger),
              "cross_source_total": None,
              "coverage_note": "Scopes differ. No cross-source total. Hermes internal retries and dropped hook events may be invisible."}
    if run_id is not None:
        report["hermes_launch_attribution"] = _launch_usage(hermes_ledger, run_id)
    return report
