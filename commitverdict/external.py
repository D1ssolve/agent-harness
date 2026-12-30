"""Model-free verification of a caller-supplied commit or patch."""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
import sys

from commitverdict import verification
from commitverdict.controller import loop
from commitverdict.policy import policy


def read_json(path, limit=1024 * 1024):
    raw = loop._read_bounded(path, limit)
    if not raw:
        raise ValueError("invalid_input_file")
    return json.loads(raw, object_pairs_hook=loop._unique_keys)


def import_spec(path):
    """Traceable draft only; never execute or resolve requirements automatically."""
    from commitverdict import spec_import

    raw = loop._read_bounded(path, 1024 * 1024)
    if not raw:
        raise ValueError("invalid_input_file")
    if path.suffix.lower() == ".json":
        spec = json.loads(raw, object_pairs_hook=loop._unique_keys)
        findings = verification.assess(spec)
        result = spec_import.draft_json(raw, spec)
    else:
        result = spec_import.draft_markdown(raw, fallback_goal=path.stem)
        spec = result["spec"]
        if not verification._strings([spec["goal"]]) or not verification._strings(spec["criteria"]):
            return {**result, "spec_valid": False, "findings": [],
                    "spec_sha256": verification.digest(spec), "issues": ["invalid_drafted_specification"]}
        findings = verification.assess(spec)
    return {**result, **findings, "spec_valid": True, "issues": []}


@dataclass(frozen=True, kw_only=True)
class Change:
    base: str
    candidate: str | None = None
    patch: Path | None = None

    def snapshot(self):
        """Bind a patch to the bytes that will actually be applied."""
        if (self.candidate is None) == (self.patch is None):
            raise ValueError("expected_one_change")
        if self.patch is None:
            return {"base": self.base, "candidate": self.candidate}, None
        raw = loop._read_bounded(self.patch, 8 * 1024 * 1024)
        if not raw:
            raise ValueError("invalid_patch")
        return {"base": self.base, "patch_sha256": hashlib.sha256(raw).hexdigest()}, raw


def _load(profile, external, *, repo=None, trust_host=False):
    if repo is not None and profile.resolve().is_relative_to(repo):
        raise ValueError("profile_must_be_outside_repository")
    data = read_json(profile)
    keys = {"allowed_paths", "gates", "conditional_gates", "reviewer", "verification",
            "isolation", "docker_verifier", "runtimes", "step_seconds", "total_seconds"}
    if not isinstance(data, dict) or set(data) - keys or not data.get("verification"):
        raise ValueError("invalid_external_profile")
    if data.get("isolation", "none") == "none" and repo is not None and trust_host is not True:
        raise ValueError("explicit_host_trust_required")
    for field in ("step_seconds", "total_seconds"):
        if field in data and type(data[field]) not in (int, float):
            raise ValueError("invalid_deadline")
    if not verification._strings(data["allowed_paths"]):
        raise ValueError("invalid_scope")
    for cmd in [*data["gates"], data["reviewer"]]:
        if (set(cmd) != {"name", "argv"} or not isinstance(cmd["argv"], list)
                or not all(isinstance(x, str) for x in cmd["argv"])):
            raise ValueError("invalid_command")
    configured = policy({"step_seconds": 60, "total_seconds": 300, **data, "repo": repo,
                         "max_attempts": 1, "routes": [{"name": "external", "argv": [sys.executable]}]},
                         external=external)
    loop._validate(configured)
    return configured


def inspect_profile(profile: Path):
    """Validate the operator contract without reading or executing a target."""
    return _load(profile, {"base": "0" * 40, "candidate": "1" * 40})


def _target(repo, output):
    repo = repo.resolve(strict=True)
    root = output.resolve()
    if root.is_relative_to(repo) or repo.is_relative_to(root):
        raise ValueError("output_must_be_disjoint")
    return repo, root


def verify(change: Change, *, profile: Path, repo: Path, output: Path, trust_host: bool = False):
    repo, root = _target(repo, output)
    identity, patch = change.snapshot()
    configured = _load(profile, identity, repo=repo, trust_host=trust_host)
    return _run(repo, root, configured, patch)


def _run(repo, root, configured, patch=None):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    if patch is not None:
        (root / "candidate.patch").write_bytes(patch)
    state = loop.run(repo, root / "run", configured)
    receipt = state["verification_receipt"]
    if receipt["decision"] == "accepted":
        verification.audit(configured, receipt)
    temporary = root / ".receipt.tmp"
    with temporary.open("x", encoding="utf-8") as output:
        json.dump(receipt, output, indent=2, allow_nan=False)
    temporary.replace(root / "receipt.json")
    return receipt


def audit(change: Change, *, profile: Path, receipt: Path):
    identity, _ = change.snapshot()
    configured = _load(profile, identity)
    saved = read_json(receipt, 16 * 1024 * 1024)
    try:
        return verification.audit(configured, saved)
    except ValueError as exc:
        return {"decision": "inconsistent", "reason": str(exc)}


def calibrate(*, profile: Path, repo: Path, output: Path, base: str, bad: str, good: str,
              expect_failure: str, trust_host: bool = False):
    """Run both controls under the same immutable verification plan."""
    if bad == good:
        raise ValueError("identical_controls")
    repo, root = _target(repo, output)
    configured = _load(profile, {"base": base, "candidate": bad}, repo=repo, trust_host=trust_host)
    if expect_failure not in {r["check"] for r in configured.verification["invariants"]}:
        raise ValueError("unknown_control_gate")
    expected = verification.expected_counterexample(configured, expect_failure)
    if expected is None:
        raise ValueError("docker_calibration_requires_named_evidence")
    positive = replace(configured, external={"base": base, "candidate": good})
    loop._validate(positive)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    negative = _run(repo, root / "negative", configured)
    reference = _run(repo, root / "positive", positive)
    def observed(receipt):
        return next((c["result"] for a in receipt["attempts"] for c in a["checks"]
                     if c["name"] == expect_failure), "not_run")
    # Only a specific assertion violation qualifies. A generic sandbox error is inconclusive.
    passed = (negative["decision"] == "exhausted" and observed(negative) == expected
              and reference["decision"] == "accepted" and observed(reference) == "pass"
              and all(any(r["check"] == expect_failure for r in attempt["invariants"])
                      for receipt in (negative, reference) for attempt in receipt["attempts"]))
    return {"passed": passed, "check": expect_failure, "negative": observed(negative),
            "positive": observed(reference), "verification_sha256": verification.approval(configured)}
