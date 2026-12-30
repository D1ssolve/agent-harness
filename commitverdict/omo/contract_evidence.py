"""A narrow result contract for operator-owned, pinned-image test adapters.

An adapter must capture candidate stdout/stderr, identify the actual named test
outcome and emit only this record. Generic exits or arbitrary guest output do
not establish an invariant violation. The operator must trust the adapter and
its test source, not an attacker-controlled program printing this format.
"""
import json
import re

NAME = re.compile(r"[A-Za-z0-9_.:-]{1,80}")


def valid_target(target):
    return isinstance(target, str) and bool(NAME.fullmatch(target))


def _unique(pairs):
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("duplicate keys")
    return dict(pairs)


def classify(result, target):
    try:
        value = json.loads(result.stdout, object_pairs_hook=_unique)
    except (ValueError, TypeError, RecursionError):
        return "docker_evidence_invalid"
    if (not isinstance(value, dict) or set(value) != {"protocol", "test", "outcome"}
            or value["protocol"] != "commitverdict-test-v1" or value["test"] != target):
        return "docker_evidence_invalid"
    outcome = value["outcome"]
    if outcome == "pass" and result.exit_code == 0:
        return "pass"
    if outcome == "fail" and result.exit_code == 1:
        return "docker_test_failed"
    if outcome == "error" and result.exit_code == 2:
        return "docker_adapter_error"
    return "docker_evidence_invalid"
