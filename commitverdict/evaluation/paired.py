"""Compare matching trials in saved reports without executing a candidate."""
import math
import re
import statistics


_USAGE_FIELDS = ("input", "output", "cacheRead", "cacheWrite", "total")


def _number(value):
    return type(value) in (int, float) and 0 <= value < 1e15 and math.isfinite(value)


def _natural(value):
    return type(value) is int and 0 <= value < 2**63


def _usage(value):
    """Normalize known usage fields; None marks unreported usage or an unreported field."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("invalid usage evidence")
    usage = {}
    for field in _USAGE_FIELDS:
        amount = value.get(field)
        if amount is not None and not _natural(amount):
            raise ValueError("invalid usage evidence")
        usage[field] = amount
    return usage


def _trials(report, configuration):
    if (not isinstance(report, dict) or type(report.get("version")) is not int
            or report["version"] != 1 or not isinstance(report.get("trials"), list)
            or not isinstance(report.get("budget"), dict) or not isinstance(report.get("reviewer"), str)
            or not isinstance(report.get("mode"), str) or type(report.get("model_used")) is not bool):
        raise ValueError("unsupported evaluation report")
    rows = {}
    for row in report["trials"]:
        if not isinstance(row, dict):
            raise ValueError("invalid trial")
        if row.get("configuration") != configuration:
            continue
        case, fixture, receipt = row.get("case"), row.get("fixture_sha256"), row.get("verification_receipt")
        if (not isinstance(case, str) or not case or not isinstance(fixture, str)
                or not re.fullmatch(r"[a-f0-9]{64}", fixture)
                or not isinstance(receipt, dict) or not isinstance(receipt.get("base_sha"), str)
                or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", receipt["base_sha"])
                or row.get("decision") not in ("accepted", "exhausted", "failed", "cancelled")
                or "accepted_sha" not in receipt or receipt.get("decision") != row["decision"]
                or not _number(row.get("elapsed_seconds")) or not _natural(row.get("interventions"))
                or not _natural(row.get("attempts"))
                or row.get("cost") is not None and not _number(row["cost"])):
            raise ValueError("invalid trial evidence")
        _usage(row.get("usage"))
        accepted = receipt.get("accepted_sha")
        if ((row["decision"] == "accepted") != (
                isinstance(accepted, str) and bool(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", accepted)))
                or (row["decision"] != "accepted" and accepted is not None)):
            raise ValueError("invalid accepted SHA")
        if case in rows:
            raise ValueError("duplicate case in selected configuration")
        rows[case] = row
    if not rows:
        raise ValueError("selected configuration has no trials")
    return rows


def compare_reports(left, right, left_config, right_config):
    a, b = _trials(left, left_config), _trials(right, right_config)
    for key in ("mode", "model_used", "reviewer", "budget"):
        if left[key] != right[key]:
            raise ValueError("reports differ in " + key)
    if a.keys() != b.keys():
        raise ValueError("selected configurations have different case sets")
    pairs, costs = [], ([], [])
    outcomes = dict.fromkeys(("both_accepted", "left_only", "right_only", "neither_accepted"), 0)
    accepted_times = ([], [])
    accepted_deltas = []
    usages = ({field: [] for field in _USAGE_FIELDS}, {field: [] for field in _USAGE_FIELDS})
    for case in sorted(a):
        old, new = a[case], b[case]
        old_receipt, new_receipt = old["verification_receipt"], new["verification_receipt"]
        if old["fixture_sha256"] != new["fixture_sha256"] or old_receipt["base_sha"] != new_receipt["base_sha"]:
            raise ValueError("paired trials have different fixture or base SHAs")
        old_ok, new_ok = old["decision"] == "accepted", new["decision"] == "accepted"
        outcome = ("both_accepted" if old_ok and new_ok else "left_only" if old_ok
                   else "right_only" if new_ok else "neither_accepted")
        outcomes[outcome] += 1
        elapsed_delta = new["elapsed_seconds"] - old["elapsed_seconds"]
        if old_ok and new_ok:
            accepted_times[0].append(old["elapsed_seconds"])
            accepted_times[1].append(new["elapsed_seconds"])
            accepted_deltas.append(elapsed_delta)

        old_cost, new_cost = old.get("cost"), new.get("cost")
        delta = round(new_cost - old_cost, 6) if old_cost is not None and new_cost is not None else None
        if delta is not None:
            costs[0].append(old_cost)
            costs[1].append(new_cost)
        old_usage, new_usage = _usage(old.get("usage")), _usage(new.get("usage"))
        usage_delta = {}
        for field in _USAGE_FIELDS:
            old_amount, new_amount = (old_usage or {}).get(field), (new_usage or {}).get(field)
            if old_amount is None or new_amount is None:
                usage_delta[field] = None
                continue
            usages[0][field].append(old_amount)
            usages[1][field].append(new_amount)
            usage_delta[field] = new_amount - old_amount

        def evidence(row, receipt, usage):
            return {key: row.get(key) for key in ("decision", "terminal_stage", "elapsed_seconds",
                                                  "attempts", "interventions", "cost")} | {
                "reason": receipt.get("reason"), "accepted_sha": receipt["accepted_sha"], "usage": usage}

        pairs.append({"case": case, "fixture_sha256": old["fixture_sha256"], "base_sha": old_receipt["base_sha"],
                      "left": evidence(old, old_receipt, old_usage),
                      "right": evidence(new, new_receipt, new_usage),
                      "accepted_delta": int(new["decision"] == "accepted") - int(old["decision"] == "accepted"),
                      "elapsed_seconds_delta": round(elapsed_delta, 3),
                      "interventions_delta": new["interventions"] - old["interventions"],
                      "cost_delta_right_minus_left": delta,
                      "usage_delta_right_minus_left": usage_delta})

    def summary(report, configuration, rows, paired_costs, paired_usage):
        accepted = sum(row["decision"] == "accepted" for row in rows.values())
        return {"configuration": configuration, "implementation_sha256": report.get("implementation_sha256"),
                "trials": len(rows), "accepted": accepted, "acceptance_rate": accepted / len(rows),
                "median_seconds": statistics.median(row["elapsed_seconds"] for row in rows.values()),
                "interventions": sum(row["interventions"] for row in rows.values()),
                "cost_on_paired_observations": round(math.fsum(paired_costs), 6) if paired_costs else None,
                "usage_on_paired_observations": {field: sum(amounts) if amounts else None
                                                 for field, amounts in paired_usage.items()}}

    left_summary = summary(left, left_config, a, costs[0], usages[0])
    right_summary = summary(right, right_config, b, costs[1], usages[1])
    return {"version": 1, "mode": left["mode"], "model_used": left["model_used"],
            "reviewer": left["reviewer"], "budget": left["budget"],
            "left": left_summary, "right": right_summary,
            "accepted_delta": right_summary["accepted"] - left_summary["accepted"],
            "median_seconds_delta": round(right_summary["median_seconds"] - left_summary["median_seconds"], 3),
            "interventions_delta": right_summary["interventions"] - left_summary["interventions"],
            "acceptance_outcomes": outcomes,
            "time_to_acceptance": {
                "paired_cases": len(accepted_deltas),
                "left_median_seconds": statistics.median(accepted_times[0]) if accepted_deltas else None,
                "right_median_seconds": statistics.median(accepted_times[1]) if accepted_deltas else None,
                "median_paired_delta_seconds": round(statistics.median(accepted_deltas), 3)
                if accepted_deltas else None,
            },
            "paired_cases": len(pairs), "paired_cost_observations": len(costs[0]),
            "cost_delta_right_minus_left": round(math.fsum(costs[1]) - math.fsum(costs[0]), 6) if costs[0] else None,
            "paired_usage_observations": {field: len(usages[0][field]) for field in _USAGE_FIELDS},
            "usage_delta_right_minus_left": {
                field: sum(usages[1][field]) - sum(usages[0][field]) if usages[0][field] else None
                for field in _USAGE_FIELDS},
            "pairs": pairs}
