"""Operator-owned verification rules shared by managed and external candidates."""
from __future__ import annotations

import hashlib
import json
import os
import re

ID = re.compile(r"[A-Za-z0-9_.:-]{1,80}")
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
LEVELS = ("standard", "advanced", "critical")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _strings(items):
    return (isinstance(items, list) and 1 <= len(items) <= 256
            and all(isinstance(x, str) and x.strip() and len(x) <= 4096 and "\x00" not in x for x in items)
            and len(set(items)) == len(items))


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def assess(spec):
    """Produce review questions, never silently resolve a business ambiguity."""
    _require(isinstance(spec, dict) and set(spec) == {"goal", "criteria"}
             and _strings([spec["goal"]]) and _strings(spec["criteria"]), "invalid_specification")
    questions = []
    patterns = {
        "unresolved": r"\b(?:tbd|todo|fixme|уточнить)\b|\?\?+",
        "threshold": r"\b(?:fast|quickly|efficiently|быстро|эффективно)\b",
        "identity": r"\b(?:idempoten\w*|duplicate\w*|повтор\w*|идемпот\w*)\b",
        "concurrency": r"\b(?:lock\w*|concurrent\w*|блокиров\w*|параллель\w*)\b",
        "boundary": r"\b(?:before|after|until|limit|лимит\w*|порог\w*)\b",
    }
    challenges = {
        "unresolved": ("A placeholder grants discretion", "Two owners choose opposite defaults"),
        "threshold": ("The average is sufficient", "The 99th percentile exceeds the target"),
        "identity": ("Each delivery is a new event", "Replay the same ID after a restart"),
        "concurrency": ("All writes are sequential", "Two writers read the same version before committing"),
        "boundary": ("The boundary is always inclusive", "Compare exactly at the limit and one unit beyond"),
    }
    for i, s in enumerate([spec["goal"], *spec["criteria"]]):
        for code, pattern in patterns.items():
            if re.search(pattern, s, re.IGNORECASE):
                interpretation, scenario = challenges[code]
                questions.append({"criterion": i, "category": code, "interpretation": interpretation,
                                  "scenario": scenario})
    return {"spec_sha256": digest(spec), "findings": questions}


def validate(p):
    v = p.verification
    if v is None:
        return
    _require(isinstance(v, dict) and {"spec", "invariants"} <= set(v) <= {
        "spec", "invariants", "risk", "review", "suite_id", "approval_sha256"}, "invalid_verification")
    spec = v["spec"]
    assess(spec)
    _require(v.get("risk", "standard") in LEVELS, "invalid_risk")
    _require("suite_id" not in v or _strings([v["suite_id"]]), "invalid_suite")
    names = [g.name for g in p.gates] + [r.gate.name for r in p.conditional_gates] + [p.reviewer.name]
    _require(_strings(names) and all(ID.fullmatch(n) for n in names), "ambiguous_check_id")
    conditional = {r.gate.name: set(r.paths) for r in p.conditional_gates}
    rules = v["invariants"]
    _require(isinstance(rules, list) and 1 <= len(rules) <= 256, "invalid_invariants")
    seen = set()
    for rule in rules:
        _require(isinstance(rule, dict) and {"id", "check"} <= set(rule) <= {
            "id", "check", "paths", "risk", "example", "criterion"}, "invalid_invariant")
        ident, check = rule["id"], rule["check"]
        _require(isinstance(ident, str) and ID.fullmatch(ident) and ident not in seen, "invalid_invariant_id")
        seen.add(ident)
        _require(check in names[:-1], "missing_invariant_gate")
        paths = rule.get("paths", list(p.allowed_paths))
        _require(_strings(paths) and set(paths) <= set(p.allowed_paths), "invalid_invariant_scope")
        _require(check not in conditional or set(paths) <= conditional[check], "incomplete_gate_scope")
        _require(rule.get("risk", "standard") in LEVELS, "invalid_invariant_risk")
        if "criterion" in rule:
            _require(type(rule["criterion"]) is int and 1 <= rule["criterion"] <= len(spec["criteria"]),
                     "invalid_criterion")
        if "example" in rule:
            example = rule["example"]
            _require(isinstance(example, dict) and set(example) == {"input", "expected"}
                     and len(json.dumps(example, allow_nan=False)) <= 512, "invalid_example")


def level(v):
    return max([v.get("risk", "standard"), *(r.get("risk", "standard") for r in v["invariants"])],
               key=LEVELS.index)


def admission(p):
    v = p.verification
    report = assess(v["spec"])
    risk = level(v)
    report.update(risk=risk, issues=[])
    reasons = report["issues"]
    if any(x["category"] == "unresolved" for x in report["findings"]):
        reasons.append("requires_clarification")
    if risk != "standard" or "review" in v:
        review = v.get("review", {})
        if (not isinstance(review, dict) or set(review) != {"spec_sha256", "cases"}
                or review["spec_sha256"] != report["spec_sha256"]
                or not isinstance(review["cases"], list) or not review["cases"]):
            reasons.append("spec_review_required")
        else:
            covered = set()
            for case in review["cases"]:
                if (not isinstance(case, dict) or set(case) != {"id", "interpretation", "scenario", "resolution"}
                        or not _strings(list(case.values())) or case["resolution"] != "resolved"
                        or case["id"] not in {r["id"] for r in v["invariants"]}):
                    reasons.append("unresolved_review_case")
                    break
                covered.add(case["id"])
            mapped = {r.get("criterion") for r in v["invariants"] if r["id"] in covered}
            if not set(range(1, len(v["spec"]["criteria"])+1)) <= mapped:
                reasons.append("uncovered_criterion")
    if risk == "critical":
        if p.isolation == "none":
            reasons.append("isolation_required")
        if not v.get("suite_id"):
            reasons.append("trusted_suite_required")
        if v.get("approval_sha256") != approval(p):
            reasons.append("operator_approval_required")
    return report


def approval(p):
    """Fingerprint the exact review, scope and checking commands the operator authorizes."""
    return digest({"verification": {k: x for k, x in p.verification.items() if k != "approval_sha256"},
                   "scope": p.allowed_paths, "isolation": p.isolation, "image": p.docker_verifier,
                   "runtimes": p.runtimes, "checks": [(g.name, g.argv) for g in (*p.gates, p.reviewer)],
                   "conditional": [(r.gate.name, r.gate.argv, r.paths) for r in p.conditional_gates]})


def applicable(v, files):
    return [r for r in v["invariants"] if "paths" not in r or not set(files).isdisjoint(r["paths"])]


def failures(v, files, check):
    # Only operator-approved examples can be sent back. Raw output stays private.
    return [{"id": r["id"], "check": check, **({"example": r["example"]} if "example" in r else {})}
            for r in applicable(v, files) if r["check"] == check]


def feedback():
    raw = os.environ.get("HARNESS_COUNTEREXAMPLES", "")
    if raw and len(raw) <= 16384:
        rows = json.loads(raw)
        if isinstance(rows, list):
            return rows
    return []


def enrich(result, state, p):
    v = p.verification
    result.update(version=2, mode="external" if p.external else "managed",
                  admission=state.get("admission"), contract_sha256=digest(v["spec"]),
                  suite_id=v.get("suite_id"), verification_sha256=approval(p),
                  counterexamples=state.get("counterexamples", []))
    if p.external:
        result["requested_candidate"] = p.external.get("candidate")
        result["patch_sha256"] = p.external.get("patch_sha256")
    changes = None
    for attempt in result["attempts"]:
        if p.external:
            attempt["executor"] = {"name": "external", "result": "not_run"}
        changes = next((e["files"] for e in state["events"] if e["stage"] == "scope"
                        and e["attempt"] == attempt["attempt"]), None)
        attempt["invariants"] = []
        if changes is None:
            continue
        status = {c["name"]: c["result"] for c in attempt["checks"]}
        attempt["invariants"] = [{"id": r["id"], "check": r["check"], "result": status[r["check"]]}
                                 for r in applicable(v, changes)]
    last = result["attempts"][-1] if result["attempts"] else {}
    result["unverified_properties"] = [r["id"] for r in last.get("invariants", []) if r["result"] != "pass"]
    if not last.get("candidate_sha") or changes is None:
        result["unverified_properties"] = [r["id"] for r in v["invariants"]]


def graph(p):
    """Portable, local JSON-LD projection of the specification and its check dependencies."""
    v = p.verification
    spec = v["spec"]
    root = "urn:axiom:" + approval(p) + ":"
    def link(kind, key):
        return {"@id": root + kind + ":" + str(key)}
    nodes = [{**link("spec", 0), "@type": "Specification", "goal": spec["goal"],
              "risk": level(v), "criteria": [link("criterion", i) for i in range(1, len(spec["criteria"])+1)]}]
    for i, criterion in enumerate(spec["criteria"], 1):
        nodes.append({**link("criterion", i), "@type": "Criterion", "description": criterion})
    for check in (*p.gates, *(r.gate for r in p.conditional_gates), p.reviewer):
        nodes.append({**link("check", check.name), "@type": "Check", "name": check.name})
    for rule in v["invariants"]:
        nodes.append({**link("invariant", rule["id"]), "@type": "Invariant", "name": rule["id"],
                      "verifies": link("criterion", rule["criterion"]) if "criterion" in rule else link("spec", 0),
                      "checkedBy": link("check", rule["check"]), "paths": list(rule.get("paths", p.allowed_paths))})
    return {"@context": {"@vocab": "urn:axiom:v2:"}, "@graph": nodes}
