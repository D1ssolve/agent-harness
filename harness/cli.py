"""Operator CLI. Profiles and check commands must come from a trusted source."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from harness import __version__, server, verification
from harness.controller import loop


def read_json(path, limit=1024 * 1024):
    raw = loop._read_bounded(path, limit)
    if not raw:
        raise ValueError("invalid_input_file")
    return json.loads(raw, object_pairs_hook=loop._unique_keys)


def import_spec(path):
    """Draft only. Never interpret text from the checkout as an operator command."""
    if path.suffix.lower() == ".json":
        spec = read_json(path)
    else:
        raw = loop._read_bounded(path, 1024 * 1024)
        if not raw:
            raise ValueError("invalid_input_file")
        lines = raw.decode("utf-8").splitlines()
        criteria = []
        title = None
        fence = None
        for line in lines:
            line = line.strip()
            if line.startswith(("```", "~~~")):
                fence = None if fence == line[:3] else line[:3]
                continue
            if fence:
                continue
            if not title and line.startswith("# "):
                title = line[2:].strip()
            match = re.match(r"^(?:#{2,6}\s+(?:Requirement|Scenario):\s*|[-*]\s+\[[ xX]\]\s+|[-*]\s+\*\*FR-\d+\*\*:\s*)(.+)", line)
            if match:
                criteria.append(match.group(1).strip())
        spec = {"goal": title or path.stem, "criteria": criteria}
    return {"spec": spec, **verification.assess(spec)}


def external_policy(args, external):
    data = read_json(args.profile)
    keys = {"allowed_paths", "gates", "conditional_gates", "reviewer", "verification",
            "isolation", "docker_verifier", "runtimes", "step_seconds", "total_seconds"}
    if not isinstance(data, dict) or set(data) - keys or not data.get("verification"):
        raise ValueError("invalid_external_profile")
    if data.get("isolation", "none") == "none" and args.mode in ("verify", "calibrate") and not args.trust_host:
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
    return server.policy({"step_seconds": 60, "total_seconds": 300, **data, "repo": getattr(args, "repo", None),
                          "max_attempts": 1, "routes": [{"name": "external", "argv": [sys.executable]}]},
                         external=external)


def candidate_policy(args):
    patch = None
    ext = {"base": args.base}
    if args.patch:
        patch = loop._read_bounded(args.patch, 8 * 1024 * 1024)
        if not patch:
            raise ValueError("invalid_patch")
        ext["patch_sha256"] = hashlib.sha256(patch).hexdigest()
    else:
        ext["candidate"] = args.candidate
    policy = external_policy(args, ext)
    loop._validate(policy)
    return policy, patch


def verify(args, *, policy=None):
    repo = args.repo.resolve(strict=True)
    if args.profile.resolve().is_relative_to(repo):
        raise ValueError("profile_must_be_outside_repository")
    if policy is None:
        policy, patch = candidate_policy(args)
    else:
        patch = None
    root = args.output.resolve()
    if root.is_relative_to(repo) or repo.is_relative_to(root):
        raise ValueError("output_must_be_disjoint")
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    if args.patch:
        (root / "candidate.patch").write_bytes(patch)
    state = loop.run(repo, root / "run", policy)
    receipt = state["verification_receipt"]
    if receipt["decision"] == "accepted":
        verification.audit(policy, receipt)
    temporary = root / ".receipt.tmp"
    with temporary.open("x", encoding="utf-8") as output:
        json.dump(receipt, output, indent=2, allow_nan=False)
    temporary.replace(root / "receipt.json")
    return receipt


def calibrate(args):
    """Run a known failing and a known good SHA against one immutable verification plan."""
    from dataclasses import replace
    if args.bad == args.good:
        raise ValueError("identical_controls")
    root = args.output.resolve()
    repo = args.repo.resolve(strict=True)
    if root.is_relative_to(repo) or repo.is_relative_to(root):
        raise ValueError("output_must_be_disjoint")
    data = vars(args)
    bad = argparse.Namespace(**data, candidate=args.bad, patch=None)
    bad.output = root / "negative"
    good = argparse.Namespace(**data, candidate=args.good, patch=None)
    good.output = root / "positive"
    policy, _ = candidate_policy(bad)
    if args.expect_failure not in {r["check"] for r in policy.verification["invariants"]}:
        raise ValueError("unknown_control_gate")
    positive = replace(policy, external={"base": args.base, "candidate": args.good})
    loop._validate(positive)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    negative = verify(bad, policy=policy)
    reference = verify(good, policy=positive)
    def observed(receipt):
        return next((c["result"] for a in receipt["attempts"] for c in a["checks"]
                     if c["name"] == args.expect_failure), "not_run")
    # Only a specific assertion violation qualifies. A generic sandbox error is inconclusive.
    passed = (negative["decision"] == "exhausted" and observed(negative) == "exit_1"
              and reference["decision"] == "accepted" and observed(reference) == "pass"
              and all(any(r["check"] == args.expect_failure for r in attempt["invariants"])
                      for receipt in (negative, reference) for attempt in receipt["attempts"]))
    return {"passed": passed, "check": args.expect_failure, "negative": observed(negative),
            "positive": observed(reference), "verification_sha256": verification.approval(policy)}


def managed(args):
    folder = server.start_job(args.control.resolve(strict=True),
                              {"job": args.job, "request_id": args.request_id})
    while True:
        result = server.summary(folder)
        if result["status"] not in ("queued", "running"):
            return dict(result, run_id=folder.name)
        time.sleep(.15)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["evaluate"]:
        from harness.evaluation.__main__ import main as evaluate
        return evaluate(argv[1:])
    parser = argparse.ArgumentParser(prog="axiom", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("demo", help="repair and verify a trusted fixture without any model or network")
    modes.add_parser("evaluate", help="evaluation corpus and registered comparisons")
    spec = modes.add_parser("spec", help="inspect a JSON spec or draft one from Markdown")
    spec.add_argument("document", type=Path)
    run = modes.add_parser("run", help="run a registered isolated job")
    run.add_argument("job")
    run.add_argument("--control", type=Path, required=True)
    run.add_argument("--request-id")
    for mode, help_text in {
        "preflight": "validate a policy and report required approvals",
        "graph": "export the policy as JSON-LD",
        "verify": "check a commit or patch without calling an executor",
        "calibrate": "require a known violation and a passing reference for a gate",
        "audit": "compare a trusted receipt with the expected change and current policy",
    }.items():
        command = modes.add_parser(mode, help=help_text)
        command.add_argument("--profile", required=True, type=Path)
        if mode in ("verify", "calibrate"):
            command.add_argument("--trust-host", action="store_true", help="allow unsandboxed trusted commands")
            command.add_argument("--repo", required=True, type=Path)
            command.add_argument("--output", required=True, type=Path, help="new private run directory")
        if mode == "calibrate":
            for key in ("base", "bad", "good", "expect-failure"):
                command.add_argument("--" + key, required=True)
        if mode == "audit":
            command.add_argument("--receipt", required=True, type=Path)
        if mode in ("verify", "audit"):
            command.add_argument("--base", required=True)
            source = command.add_mutually_exclusive_group(required=True)
            source.add_argument("--candidate")
            source.add_argument("--patch", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.mode == "demo":
            from harness.demo import run as demo
            result = demo()
            ok = result["passed"]
        elif args.mode == "spec":
            result = import_spec(args.document)
            ok = not any(x["category"] == "unresolved" for x in result["findings"])
        elif args.mode in ("preflight", "graph"):
            p = external_policy(args, {"base": "0"*40, "candidate": "1"*40})
            loop._validate(p)
            result = {**verification.admission(p), "approval_sha256": verification.approval(p)}
            ok = not result["issues"]
            if args.mode == "graph":
                result = verification.graph(p)
        elif args.mode == "calibrate":
            result = calibrate(args)
            ok = result["passed"]
        elif args.mode == "audit":
            p, _ = candidate_policy(args)
            receipt = read_json(args.receipt, 16 * 1024 * 1024)
            try:
                result = verification.audit(p, receipt)
                ok = True
            except ValueError as exc:
                result = {"decision": "inconsistent", "reason": str(exc)}
                ok = False
        elif args.mode == "run":
            result = managed(args)
            ok = result["status"] == "accepted"
        else:
            result = verify(args)
            ok = result["decision"] == "accepted"
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0 if ok else 1
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError,
            subprocess.SubprocessError) as exc:
        message = str(exc)
        reason = message if type(exc) is ValueError and re.fullmatch("[a-z_]{1,80}", message) else type(exc).__name__
        print(json.dumps({"decision": "error", "reason": reason}), file=sys.stderr)
        return 2
