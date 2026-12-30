"""Interpret bounded Go test JSON from an operator-pinned verifier.

A generic nonzero exit is never a verified counterexample. The operator owns
the test source, selection and image; this validates observed test events, not
the truth of arbitrary assertions or of a malicious toolchain.
"""
import json
import re

PACKAGE = re.compile(r"[A-Za-z0-9_.~/-]{1,240}")
TEST = re.compile(r"Test[A-Za-z0-9_]{1,160}")


def valid_target(target):
    return (isinstance(target, dict) and set(target) == {"package", "test"}
            and isinstance(target["package"], str) and PACKAGE.fullmatch(target["package"])
            and isinstance(target["test"], str) and TEST.fullmatch(target["test"]))


def classify(result, target):
    package, test = target["package"], target["test"]
    started = False
    terminal = []
    package_end = []
    unexpected_failure = False
    build_failed = False
    try:
        for line in result.stdout.splitlines():
            event = json.loads(line)
            if not isinstance(event, dict) or not isinstance(event.get("Action"), str):
                return "docker_evidence_invalid"
            action, pkg, name = event["Action"], event.get("Package"), event.get("Test")
            if action == "build-fail" or event.get("FailedBuild"):
                build_failed = True
            if action == "fail" and pkg != package:
                unexpected_failure = True
            if pkg != package:
                continue
            if name == test:
                if action == "run":
                    if started or terminal or package_end:
                        return "docker_evidence_invalid"
                    started = True
                elif action in ("pass", "fail", "skip"):
                    if not started or terminal or package_end:
                        return "docker_evidence_invalid"
                    terminal.append(action)
            elif name is None and action in ("pass", "fail", "skip"):
                if package_end:
                    return "docker_evidence_invalid"
                package_end.append(action)
            elif action == "fail" and isinstance(name, str) and not name.startswith(test + "/"):
                unexpected_failure = True
    except (ValueError, TypeError):
        return "docker_evidence_invalid"
    if build_failed:
        return "docker_build_failed"
    if unexpected_failure or not started or len(terminal) != 1:
        return "docker_evidence_invalid"
    if result.exit_code == 0 and terminal == ["pass"] and package_end == ["pass"]:
        return "pass"
    if result.exit_code == 1 and terminal == ["fail"] and package_end == ["fail"]:
        return "docker_test_failed"
    return "docker_evidence_invalid"
