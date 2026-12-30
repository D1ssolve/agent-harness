"""Operator CLI. Profiles and check commands must come from a trusted source."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from commitverdict import __version__, external, verification


def managed(args):
    from commitverdict import server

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
        from commitverdict.evaluation.__main__ import main as evaluate
        return evaluate(argv[1:])
    parser = argparse.ArgumentParser(prog="commitverdict", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    modes = parser.add_subparsers(dest="mode", required=True)
    demo_parser = modes.add_parser("demo", help="repair and verify a trusted fixture without any model or network")
    demo_parser.add_argument("--summary", action="store_true", help="show a compact human-readable explanation")
    modes.add_parser("evaluate", help="evaluation corpus and registered comparisons")
    spec = modes.add_parser("spec", help="inspect a JSON spec or draft one from Markdown")
    spec.add_argument("document", type=Path)
    spec.add_argument("--strict-coverage", action="store_true", help="fail if Markdown contains unclassified material")
    regression = modes.add_parser("regression-draft", help="draft a reusable rule from a trusted failed verification")
    regression.add_argument("--profile", type=Path, required=True)
    regression.add_argument("--receipt", type=Path, required=True)
    regression.add_argument("--repo", type=Path, required=True)
    regression.add_argument("--invariant", required=True)
    regression.add_argument("--output", type=Path, required=True, help="new private registry file")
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
            from commitverdict.demo import run as demo, summarize
            result = demo()
            ok = result["passed"]
            if args.summary:
                print(summarize(result))
                return 0 if ok else 1
        elif args.mode == "spec":
            result = external.import_spec(args.document)
            ok = result["spec_valid"] and not any(x["category"] == "unresolved" for x in result["findings"])
            if args.strict_coverage and result["coverage"] is not None:
                ok = ok and result["coverage"]["complete"]
        elif args.mode == "regression-draft":
            from commitverdict.regressions import draft
            result = draft(profile=args.profile, receipt=args.receipt, repo=args.repo,
                           invariant=args.invariant, output=args.output)
            ok = result["decision"] == "drafted"
        elif args.mode in ("preflight", "graph"):
            p = external.inspect_profile(args.profile)
            result = {**verification.admission(p), "approval_sha256": verification.approval(p)}
            ok = not result["issues"]
            if args.mode == "graph":
                result = verification.graph(p)
        elif args.mode == "calibrate":
            result = external.calibrate(
                profile=args.profile, repo=args.repo, output=args.output, base=args.base,
                bad=args.bad, good=args.good, expect_failure=args.expect_failure, trust_host=args.trust_host)
            ok = result["passed"]
        elif args.mode == "run":
            result = managed(args)
            ok = result["status"] == "accepted"
        else:
            change = external.Change(base=args.base, candidate=args.candidate, patch=args.patch)
            if args.mode == "audit":
                result = external.audit(change, profile=args.profile, receipt=args.receipt)
                ok = result["decision"] == "consistent"
            else:
                result = external.verify(change, profile=args.profile, repo=args.repo,
                                         output=args.output, trust_host=args.trust_host)
                ok = result["decision"] == "accepted"
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0 if ok else 1
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError,
            subprocess.SubprocessError) as exc:
        message = str(exc)
        reason = message if type(exc) is ValueError and re.fullmatch("[a-z_]{1,80}", message) else type(exc).__name__
        print(json.dumps({"decision": "error", "reason": reason}), file=sys.stderr)
        return 2
