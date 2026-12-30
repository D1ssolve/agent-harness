"""Draft a portable registry rule from a trusted, rejected external receipt.

A rejected receipt is not an acceptance proof, and no receipt authenticates its
producer. The operator must independently trust the receipt and profile. No
text, input, expected value, log, or command is copied from the receipt.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from commitverdict import __version__, external, verification
from commitverdict.controller import loop


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def draft(*, profile: Path, receipt: Path, repo: Path, invariant: str, output: Path):
    _require(not output.is_symlink(), "output_must_not_be_symlink")
    repo, output = external._target(repo, output)
    _require(not receipt.resolve().is_relative_to(repo), "receipt_inside_repository")
    raw = loop._read_bounded(receipt, 16 * 1024 * 1024)
    _require(raw, "invalid_input_file")
    saved = json.loads(raw, object_pairs_hook=loop._unique_keys)
    _require(isinstance(saved, dict) and saved.get("version") == 2
             and saved.get("engine_version") == __version__ and saved.get("mode") == "external",
             "unsupported_receipt")
    _require(saved.get("decision") == "exhausted" and saved.get("accepted_sha") is None,
             "expected_rejected_receipt")
    base, requested, patch = (saved.get(k) for k in ("base_sha", "requested_candidate", "patch_sha256"))
    _require(isinstance(base, str) and verification.SHA.fullmatch(base), "invalid_source_identity")
    if requested is not None:
        _require(patch is None and isinstance(requested, str) and verification.SHA.fullmatch(requested)
                 and len(requested) == len(base) and requested != base, "invalid_source_identity")
        identity = {"base": base, "candidate": requested}
    else:
        _require(isinstance(patch, str) and len(patch) == 64 and verification.SHA.fullmatch(patch),
                 "invalid_source_identity")
        identity = {"base": base, "patch_sha256": patch}
    # _load validates paths, registry pins and the profile, but does not run
    # commands. Host trust is passed only for inspecting this previous policy.
    p = external._load(profile, identity, repo=repo, trust_host=True)
    admission = verification.admission(p)
    _require(not admission["issues"] and saved.get("admission") == admission
             and saved.get("verification_sha256") == verification.approval(p)
             and saved.get("contract_sha256") == admission["spec_sha256"]
             and saved.get("suite_id") == p.verification.get("suite_id")
             and saved.get("registry_sha256") == p.verification.get("registry", {}).get("sha256")
             and saved.get("isolation", "none") == p.isolation
             and saved.get("verifier_image_id") == (p.docker_verifier or {}).get("image_id"),
             "stale_policy")
    rows = saved.get("attempts")
    _require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict),
             "expected_one_attempt")
    row = rows[0]
    sha = row.get("candidate_sha")
    _require(row.get("attempt") == 1 and isinstance(sha, str) and verification.SHA.fullmatch(sha)
             and len(sha) == len(base) and sha != base and (requested is None or requested == sha)
             and row.get("executor") == {"name": "external", "result": "not_run"},
             "invalid_source_identity")
    paths = row.get("changed_paths")
    _require(verification._strings(paths) and set(paths) <= set(p.allowed_paths), "invalid_evidence_scope")
    rules = [r for r in verification.applicable(p.verification, paths) if r["id"] == invariant]
    _require(len(rules) == 1 and "example" in rules[0], "no_approved_example")
    rule = rules[0]
    failure = verification.expected_counterexample(p, rule["check"])
    _require(failure is not None, "not_observed_regression")
    expected = []
    target = None
    for role, gate, required in verification.check_plan(p, paths):
        if target is not None:
            result = "not_run"
        elif role == "gate" and gate.name == rule["check"] and required:
            result, target = failure, gate
        else:
            result = "pass" if required else "not_applicable"
        expected.append({"role": role, "name": gate.name, "result": result, "status": verification.status(result)})
    expected_evidence = verification.evidence(p.verification, paths, expected)
    _require(target is not None and row.get("checks") == expected
             and row.get("invariants") == expected_evidence
             and saved.get("unverified_properties") == [r["id"] for r in expected_evidence if r["result"] != "pass"]
             and invariant in saved["unverified_properties"]
             and row.get("rollback_reason") == f"gate/{target.name}/{failure}"
             and saved.get("reason") == f"attempt_budget/gate/{target.name}/{failure}", "not_observed_regression")

    # This is a draft of the operator-owned example and rule, never values from
    # saved counterexamples/raw feedback. Do not carry observation strings,
    # original task criteria, or commands. Do not lower effective source risk.
    sample = rule["example"]
    shared = {"id": rule["id"], "check": rule["check"], "paths": rule.get("paths", list(p.allowed_paths)),
              "risk": verification.level(p.verification),
              "example": {"input": sample["input"], "expected": sample["expected"]}}
    registry_raw = (json.dumps({"invariants": [shared]}, sort_keys=True, ensure_ascii=False,
                               allow_nan=False, indent=2) + "\n").encode("utf-8")
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(registry_raw)
    return {"decision": "drafted", "review_required": True, "not_activated": True,
            "invariant": invariant, "check": rule["check"], "risk": shared["risk"],
            "source_receipt_sha256": hashlib.sha256(raw).hexdigest(), "source_candidate_sha": sha,
            "source_verification_sha256": verification.approval(p),
            "source_gate_argv_sha256": verification.digest(list(target.argv)),
            "registry_sha256": hashlib.sha256(registry_raw).hexdigest(), "registry": str(output)}
