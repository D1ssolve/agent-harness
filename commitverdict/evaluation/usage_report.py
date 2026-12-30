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
_MAX_OBSERVATIONS = 1024 * 1024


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


def _cost(value):
    return value if type(value) in (int, float) and 0 <= value < 10**15 and math.isfinite(value) else None


def _read_regular(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError
    return raw


def _unique_keys(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError
        result[k] = v
    return result


def _interventions(path, state_bytes, numbers):
    """Optional operator observation bound to this snapshot, not inferred from retries."""
    if path is None:
        return {"status": "not_recorded", "total": None}, {}
    try:
        data = json.loads(_read_regular(path, _MAX_OBSERVATIONS), object_pairs_hook=_unique_keys)
        if (not isinstance(data, dict) or set(data) != {"version", "state_sha256", "attempts"}
                or type(data["version"]) is not int or data["version"] != 1
                or data["state_sha256"] != sha256(state_bytes).hexdigest()
                or not isinstance(data["attempts"], list)):
            raise ValueError
        known = {}
        number_set = set(numbers)
        for item in data["attempts"]:
            if not isinstance(item, dict) or set(item) != {"attempt", "count"}:
                raise ValueError
            n, count = _count(item["attempt"]), _count(item["count"])
            if n not in number_set or n in known or count is None:
                raise ValueError
            known[n] = count
    except (OSError, ValueError, RecursionError):
        return {"status": "unavailable", "total": None}, {}
    summary = _coverage(len(numbers), len(known), sum(known.values()), subtotal=True)
    return {**summary, "source": "operator_observations"}, known


def _attempt_metering(data, receipt, raw, observations):
    """Use the private event history, not inferred totals from a receipt. Never emit event text."""
    scope = {"scope": "controller_attempt_events_only",
             "operator_interventions": {"status": "not_recorded" if observations is None else "unavailable",
                                        "total": None}}
    if "verification_receipt" not in data:
        return {**scope, "status": "receipt_only_need_controller_state", "attempts": None}
    attempts, events = receipt.get("attempts"), data.get("events")
    if not isinstance(attempts, list) or not isinstance(events, list):
        return {**scope, "status": "unavailable", "attempts": None}
    numbers = [_count(_mapping(row).get("attempt")) for row in attempts]
    if numbers != list(range(1, len(numbers) + 1)):
        return {**scope, "status": "unavailable", "attempts": None}
    # Pair dispatch and result by role, attempt and command name. Do not guess
    # at orphan/duplicate completions. The events themselves remain private.
    rows = {n: {r: None for r in _CONTROLLER} for n in numbers}
    for event in events:
        if not isinstance(event, dict) or not isinstance(event.get("stage"), str):
            return {**scope, "status": "unavailable", "attempts": None}
        stage = event["stage"]
        role = stage.removesuffix("_result")
        if role not in _CONTROLLER:
            continue
        n, name = _count(event.get("attempt")), event.get("name")
        if n not in rows or not isinstance(name, str) or not name:
            return {**scope, "status": "unavailable", "attempts": None}
        if stage == role:
            if rows[n][role] is not None:
                return {**scope, "status": "unavailable", "attempts": None}
            rows[n][role] = {"name": name, "result": None}
        else:
            call = rows[n][role]
            if call is None or call["name"] != name or call["result"] is not None:
                return {**scope, "status": "unavailable", "attempts": None}
            call["result"] = event

    def metrics(call):
        dispatch = int(call is not None)
        result = (call or {}).get("result")
        reported = _mapping((result or {}).get("metrics"))
        tokens = _mapping(reported.get("tokens"))
        def measure(value):
            return _coverage(dispatch, int(value is not None), value)
        return {"observed_dispatches": dispatch, "results_seen": int(result is not None),
                "tokens": {dst: measure(_count(tokens.get(src))) for src, dst in _TOKENS.items()},
                "reported_cost_usd": measure(_cost(reported.get("cost")))}

    # Role counts provide a limited consistency check against the saved receipt.
    # Neither object authenticates provider billing or records human actions.
    metering = _mapping(receipt.get("metering_by_role"))
    for role in _CONTROLLER:
        item = _mapping(metering.get(role))
        observed = [metrics(row[role]) for row in rows.values()]
        dispatches = sum(row["observed_dispatches"] for row in observed)
        token_reports, usage = _mapping(item.get("token_reports")), _mapping(item.get("usage"))
        if dispatches != _count(item.get("dispatches")):
            return {**scope, "status": "unavailable", "attempts": None}
        for src, dst in _TOKENS.items():
            values = [row["tokens"][dst]["total"] for row in observed if row["tokens"][dst]["status"] == "complete"]
            if (len(values) != _count(token_reports.get(src)) or
                    (dispatches and len(values) == dispatches and
                     (type(usage.get(src)) is not int or usage[src] != sum(values)))):
                return {**scope, "status": "unavailable", "attempts": None}
        costs = [row["reported_cost_usd"]["total"] for row in observed
                 if row["reported_cost_usd"]["status"] == "complete"]
        # Match the controller's chronological addition, not Python-version-
        # dependent float summation (Python 3.12+ sum is more accurate).
        observed_cost = 0
        for cost in costs:
            observed_cost += cost
        if (len(costs) != _count(item.get("cost_reports")) or
                (dispatches and len(costs) == dispatches and
                 (type(item.get("cost")) not in (int, float) or item["cost"] != observed_cost))):
            return {**scope, "status": "unavailable", "attempts": None}
    scope["operator_interventions"], counts = _interventions(observations, raw, numbers)
    return {**scope, "status": "available", "attempts": [
        {"attempt": n, "roles": {role: metrics(call) for role, call in roles.items()},
         "operator_interventions": {"status": "reported" if n in counts else "unknown",
                                    "total": counts.get(n)}}
        for n, roles in rows.items()]}


def _receipt_report(path, observations):
    scope = {"scope": "one_verification_receipt", "status": "not_provided"}
    if path is None:
        return scope
    try:
        raw = _read_regular(path, _MAX_RECEIPT)
        data = _mapping(json.loads(raw, object_pairs_hook=_unique_keys))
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
                                          _cost(cost)),
        }
    return {**scope, "status": "available" if metering else "legacy_no_role_metering",
            "roles": roles,
            "attempt_metering": _attempt_metering(data, receipt, raw, observations),
            "decision": decision if decision in ("accepted", "exhausted", "failed", "cancelled") else None,
            "budget_stop": reason if isinstance(reason, str) and reason in _LIMIT_REASONS else None,
            "shared_hermes_token_limit": _count(receipt.get("shared_hermes_token_limit")),
            "next_dispatch_cost_limit_usd": _cost(maximum_cost)}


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


def build_report(*, receipt=None, hermes_ledger=None, run_id=None, operator_observations=None):
    """Read only the inputs named by the operator; no prompts or raw identifiers are emitted."""
    report = {"version": 1, "controller": _receipt_report(receipt, operator_observations), "hermes": _hermes_report(hermes_ledger),
              "cross_source_total": None,
              "coverage_note": "Scopes differ. No cross-source total. Hermes internal retries and dropped hook events may be invisible."}
    if run_id is not None:
        report["hermes_launch_attribution"] = _launch_usage(hermes_ledger, run_id)
    return report
