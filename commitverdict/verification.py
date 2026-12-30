"""Operator-owned verification rules shared by managed and external candidates."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import re

from commitverdict import __version__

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
        "authorization": r"\b(?:role|tenant|admin|permission|роль|админ\w*|доступ\w*)\b",
        "quantifier": r"\b(?:always|never|every|only|всегда|никогда|только)\b",
        "boundary": r"\b(?:before|after|until|limit|лимит\w*|порог\w*)\b",
    }
    challenges = {
        "unresolved": ("A placeholder grants discretion", "Two owners choose opposite defaults"),
        "threshold": ("The average is sufficient", "The 99th percentile exceeds the target"),
        "identity": ("Each delivery is a new event", "Replay the same ID after a restart"),
        "concurrency": ("All writes are sequential", "Two writers read the same version before committing"),
        "authorization": ("A role is global", "An administrator from a different tenant requests the object"),
        "quantifier": ("A single passing example establishes the rule", "Test the exception and the empty set"),
        "boundary": ("The boundary is always inclusive", "Compare exactly at the limit and one unit beyond"),
    }
    for i, s in enumerate([spec["goal"], *spec["criteria"]]):
        for code, pattern in patterns.items():
            if re.search(pattern, s, re.IGNORECASE):
                interpretation, scenario = challenges[code]
                questions.append({"criterion": i, "category": code, "interpretation": interpretation,
                                  "scenario": scenario, "status": "requires_clarification" if code == "unresolved" else "review"})
    return {"spec_sha256": digest(spec), "findings": questions}


def load_registry(v, allowed, repo=None):
    """Expand shared, operator-pinned rules into this run's immutable policy snapshot."""
    if not isinstance(v, dict) or "registry" not in v:
        return v
    from commitverdict.controller.loop import _literal_path, _read_bounded, _unique_keys

    ref = v["registry"]
    _require(isinstance(ref, dict) and set(ref) == {"path", "sha256"}
             and isinstance(ref["path"], str) and Path(ref["path"]).is_absolute(), "invalid_registry")
    path = Path(ref["path"])
    _require(not repo or not path.resolve().is_relative_to(Path(repo).resolve()), "registry_inside_repository")
    raw = _read_bounded(path, 1024 * 1024)
    _require(raw and hashlib.sha256(raw).hexdigest() == ref["sha256"], "registry_mismatch")
    data = json.loads(raw, object_pairs_hook=_unique_keys)
    _require(isinstance(data, dict) and set(data) == {"invariants"} and isinstance(data["invariants"], list)
             and 0 < len(data["invariants"]) <= 256, "invalid_registry")
    rules = []
    seen = set()
    for rule in data["invariants"]:
        _require(isinstance(rule, dict) and isinstance(rule.get("id"), str) and ID.fullmatch(rule["id"])
                 and rule["id"] not in seen and "criterion" not in rule, "invalid_registry_rule")
        seen.add(rule["id"])
        if "paths" in rule:
            _require(_strings(rule["paths"]), "invalid_registry_paths")
            selected = set()
            for pattern in rule["paths"]:
                prefix = pattern.endswith("/**")
                name = pattern[:-3] if prefix else pattern
                _require(_literal_path(name) and not any(c in name for c in "*?[]"), "invalid_registry_pattern")
                selected.update(p for p in allowed if (p.startswith(name + "/") if prefix else p == name))
            paths = sorted(selected)
            if not paths:
                continue
            rule = {**rule, "paths": paths}
        rules.append(rule)
    local = v.get("invariants")
    _require(isinstance(local, list) and all(isinstance(r, dict) and r.get("id") not in seen for r in local),
             "registry_shadowing")
    return {**v, "invariants": [*local, *rules]}


def validate(p):
    v = p.verification
    if v is None:
        return
    _require(isinstance(v, dict) and {"spec", "invariants"} <= set(v) <= {
        "spec", "invariants", "risk", "review", "suite_id", "approval_sha256",
        "registry", "acceptance_check", "mutation_check"}, "invalid_verification")
    spec = v["spec"]
    assess(spec)
    _require(v.get("risk", "standard") in LEVELS, "invalid_risk")
    _require("suite_id" not in v or _strings([v["suite_id"]]), "invalid_suite")
    names = [g.name for g in p.gates] + [r.gate.name for r in p.conditional_gates] + [p.reviewer.name]
    _require(_strings(names) and all(ID.fullmatch(n) for n in names), "ambiguous_check_id")
    for key in ("acceptance_check", "mutation_check"):
        if key in v:
            _require(v[key] in [g.name for g in p.gates], "required_check_must_be_unconditional")
    conditional = {r.gate.name: set(r.paths) for r in p.conditional_gates}
    rules = v["invariants"]
    _require(isinstance(rules, list) and 1 <= len(rules) <= 256, "invalid_invariants")
    _require(_strings(list(p.allowed_paths)), "invalid_scope")
    seen = set()
    covered_paths = set()
    mapped = set()
    for rule in rules:
        _require(isinstance(rule, dict) and {"id", "check"} <= set(rule) <= {
            "id", "check", "paths", "risk", "example", "criterion", "description"}, "invalid_invariant")
        ident, check = rule["id"], rule["check"]
        _require(isinstance(ident, str) and ID.fullmatch(ident) and ident not in seen, "invalid_invariant_id")
        seen.add(ident)
        _require(check in names[:-1], "missing_invariant_gate")
        paths = rule.get("paths", list(p.allowed_paths))
        _require(_strings(paths) and set(paths) <= set(p.allowed_paths), "invalid_invariant_scope")
        covered_paths.update(paths)
        _require(check not in conditional or set(paths) <= conditional[check], "incomplete_gate_scope")
        _require(rule.get("risk", "standard") in LEVELS, "invalid_invariant_risk")
        if "criterion" in rule:
            _require(type(rule["criterion"]) is int and 1 <= rule["criterion"] <= len(spec["criteria"]),
                     "invalid_criterion")
            mapped.add(rule["criterion"])
        if "description" in rule:
            _require(_strings([rule["description"]]), "invalid_description")
        if "example" in rule:
            example = rule["example"]
            _require(isinstance(example, dict) and {"input", "expected"} <= set(example) <= {"input", "expected", "observations"}
                     and len(json.dumps(example, allow_nan=False)) <= 512, "invalid_example")

            if "observations" in example:
                obs = example["observations"]
                _require(isinstance(obs, dict) and all(k == "docker_test_failed" or re.fullmatch(r"exit_[1-9][0-9]{0,2}", k) for k in obs),
                         "invalid_observations")

    _require(covered_paths == set(p.allowed_paths), "uncovered_path")
    _require(mapped == set(range(1, len(spec["criteria"]) + 1)), "uncovered_criterion")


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
            if any(r["id"] not in covered for r in v["invariants"] if r.get("risk", risk) != "standard"):
                reasons.append("unreviewed_invariant")
    if risk == "critical":
        if not v.get("acceptance_check") or not v.get("mutation_check") or v["acceptance_check"] == v["mutation_check"]:
            reasons.append("distinct_acceptance_and_mutation_required")
        if p.isolation == "none":
            reasons.append("isolation_required")
        if not v.get("suite_id"):
            reasons.append("trusted_suite_required")
        if v.get("approval_sha256") != approval(p):
            reasons.append("operator_approval_required")
    return report


def approval(p):
    """Fingerprint the exact review, scope and checking commands the operator authorizes."""
    return digest({"engine": __version__, "deadlines": [p.step_seconds, p.total_seconds],
                   "verification": {k: x for k, x in p.verification.items() if k != "approval_sha256"},
                   "scope": p.allowed_paths, "isolation": p.isolation, "image": p.docker_verifier,
                   "runtimes": p.runtimes, "checks": [(g.name, g.argv) for g in (*p.gates, p.reviewer)],
                   "conditional": [(r.gate.name, r.gate.argv, r.paths) for r in p.conditional_gates]})


def applicable(v, files):
    return [r for r in v["invariants"] if "paths" not in r or not set(files).isdisjoint(r["paths"])]


def failures(v, files, check, result):
    # Output is selected by exit code from a bounded operator-controlled vocabulary.
    rows = []
    for rule in applicable(v, files):
        if rule["check"] != check:
            continue
        row = {"id": rule["id"], "check": check, "result": result}
        if "example" in rule:
            sample = rule["example"]
            row["example"] = {"input": sample["input"], "expected": sample["expected"]}
            if result in sample.get("observations", {}):
                row["example"]["actual"] = sample["observations"][result]
        rows.append(row)
    return rows


def expected_counterexample(p, check):
    """Only a named Docker evidence contract or a trusted host test can calibrate."""
    if p.isolation != "docker":
        return "exit_1"
    config = p.docker_verifier or {}
    if any(check in config.get(key, {}) for key in ("go_tests", "contract_tests")):
        return "docker_test_failed"
    return None


def status(raw):
    if raw == "pass":
        return "passed"
    if raw in ("not_run", "not_applicable"):
        return raw
    if raw in ("no_result", "exit_3"):
        return "unknown"
    if raw in ("exit_1", "docker_test_failed"):
        return "failed"
    return "error"


def environment(p):
    return {"system": platform.system(), "machine": platform.machine(), "python": platform.python_version(),
            "isolation": p.isolation, "image_id": (p.docker_verifier or {}).get("image_id")}


def feedback():
    raw = os.environ.get("COMMITVERDICT_COUNTEREXAMPLES", "")
    if raw and len(raw) <= 16384:
        rows = json.loads(raw)
        if isinstance(rows, list):
            return rows
    return []


def evidence(v, files, checks):
    status = {c["name"]: c["result"] for c in checks}
    return [{"id": r["id"], "check": r["check"], "criterion": r.get("criterion"),
             "result": status[r["check"]]} for r in applicable(v, files)]


def check_plan(p, files):
    return ([("gate", g, True) for g in p.gates]
            + [("gate", r.gate, not set(files).isdisjoint(r.paths)) for r in p.conditional_gates]
            + [("review", p.reviewer, True)])


def audit(p, receipt):
    """Check a trusted CI receipt against a fresh expected identity and policy. No command execution."""
    ext = p.external
    _require(isinstance(receipt, dict) and receipt.get("version") == 2
             and receipt.get("engine_version") == __version__ and receipt.get("mode") == "external",
             "unsupported_receipt")
    _require(receipt.get("decision") == "accepted" and receipt.get("reason") == "checks_passed"
             and receipt.get("unverified_properties") == [], "not_accepted")
    _require(receipt.get("base_sha") == ext["base"] and receipt.get("requested_candidate") == ext.get("candidate")
             and receipt.get("patch_sha256") == ext.get("patch_sha256"), "stale_candidate")
    sha = receipt.get("accepted_sha")
    _require(isinstance(sha, str) and SHA.fullmatch(sha) and sha != ext["base"]
             and len(sha) == len(ext["base"]) and sha == ext.get("candidate", sha), "invalid_accepted_sha")
    report = admission(p)
    env = receipt.get("environment")
    _require(isinstance(env, dict) and set(env) == set(environment(p))
             and env["isolation"] == p.isolation and env["image_id"] == environment(p)["image_id"]
             and all(isinstance(env[k], str) and env[k] for k in ("system", "machine", "python")),
             "invalid_environment")
    _require(not report["issues"] and receipt.get("admission") == report
             and receipt.get("verification_sha256") == approval(p)
             and receipt.get("contract_sha256") == report["spec_sha256"]
             and receipt.get("suite_id") == p.verification.get("suite_id")
             and receipt.get("registry_sha256") == p.verification.get("registry", {}).get("sha256")
             and receipt.get("isolation", "none") == p.isolation
             and receipt.get("verifier_image_id") == (p.docker_verifier or {}).get("image_id"), "stale_policy")
    rows = receipt.get("attempts")
    _require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict), "invalid_attempts")
    row = rows[0]
    paths = row.get("changed_paths")
    _require(_strings(paths) and set(paths) <= set(p.allowed_paths), "invalid_evidence_scope")
    expected = [{"role": role, "name": gate.name, "result": "pass" if required else "not_applicable"}
                for role, gate, required in check_plan(p, paths)]
    for check in expected:
        check["status"] = status(check["result"])
    _require(row.get("attempt") == 1 and row.get("candidate_sha") == sha
             and row.get("executor") == {"name": "external", "result": "not_run"}
             and "failure" not in row and "rollback_reason" not in row
             and row.get("checks") == expected
             and row.get("invariants") == evidence(p.verification, paths, expected), "incomplete_evidence")
    return {"decision": "consistent", "accepted_sha": sha, "checks": len(expected),
            "invariants": len(row["invariants"])}


def enrich(result, state, p):
    v = p.verification
    result.update(version=2, engine_version=__version__, environment=environment(p),
                  registry_sha256=v.get("registry", {}).get("sha256"), mode="external" if p.external else "managed",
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
        for check in attempt["checks"]:
            check["status"] = status(check["result"])
        attempt["changed_paths"] = changes
        attempt["invariants"] = []
        if changes is None:
            continue
        attempt["invariants"] = evidence(v, changes, attempt["checks"])
    last = result["attempts"][-1] if result["attempts"] else {}
    result["unverified_properties"] = [r["id"] for r in last.get("invariants", []) if r["result"] != "pass"]
    if not last.get("candidate_sha") or changes is None:
        result["unverified_properties"] = [r["id"] for r in v["invariants"]]


def graph(p):
    """Portable, local JSON-LD projection of the specification and its check dependencies."""
    v = p.verification
    spec = v["spec"]
    root = "urn:commitverdict:" + approval(p) + ":"
    def link(kind, key):
        return {"@id": root + kind + ":" + str(key)}
    nodes = [{**link("spec", 0), "@type": "Specification", "goal": spec["goal"],
              "risk": level(v), "criteria": [link("criterion", i) for i in range(1, len(spec["criteria"])+1)]}]
    for i, criterion in enumerate(spec["criteria"], 1):
        nodes.append({**link("criterion", i), "@type": "Criterion", "description": criterion})
    for check in (*p.gates, *(r.gate for r in p.conditional_gates), p.reviewer):
        nodes.append({**link("check", check.name), "@type": "Check", "name": check.name})
    for rule in v["invariants"]:
        nodes.append({**link("invariant", rule["id"]), "description": rule.get("description", rule["id"]), "@type": "Invariant", "name": rule["id"],
                      "verifies": link("criterion", rule["criterion"]) if "criterion" in rule else link("spec", 0),
                      "checkedBy": link("check", rule["check"]), "paths": list(rule.get("paths", p.allowed_paths))})
    return {"@context": {"@vocab": "urn:commitverdict:v2:"}, "@graph": nodes}
