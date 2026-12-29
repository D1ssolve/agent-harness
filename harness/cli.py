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


def read_json(path):
    raw = loop._read_bounded(path, 1024 * 1024)
    if not raw:
        raise ValueError("invalid_input_file")
    return json.loads(raw, object_pairs_hook=loop._unique_keys)


def import_spec(path):
    """Draft only. Never interpret text from the checkout as an operator command."""
    if path.suffix.lower() == ".json":
        spec = read_json(path)
    else:
        lines = path.read_text(encoding="utf-8").splitlines()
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
    if data.get("isolation", "none") == "none" and not args.trust_host:
        raise ValueError("explicit_host_trust_required")
    if not verification._strings(data["allowed_paths"]):
        raise ValueError("invalid_scope")
    for cmd in [*data["gates"], data["reviewer"]]:
        if (set(cmd) != {"name", "argv"} or not isinstance(cmd["argv"], list)
                or not all(isinstance(x, str) for x in cmd["argv"])):
            raise ValueError("invalid_command")
    return server.policy({"step_seconds": 60, "total_seconds": 300, **data,
                          "max_attempts": 1, "routes": [{"name": "external", "argv": [sys.executable]}]},
                         external=external)


def verify(args):
    repo = args.repo.resolve(strict=True)
    if args.profile.resolve().is_relative_to(repo):
        raise ValueError("profile_must_be_outside_repository")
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
    root = args.output.resolve()
    if root.is_relative_to(repo) or repo.is_relative_to(root):
        raise ValueError("output_must_be_disjoint")
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    if args.patch:
        (root / "candidate.patch").write_bytes(patch)
    state = loop.run(repo, root / "run", policy)
    return state["verification_receipt"]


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
    modes.add_parser("evaluate", help="evaluation corpus and registered comparisons")
    spec = modes.add_parser("spec", help="inspect a JSON spec or draft one from Markdown")
    spec.add_argument("document", type=Path)
    run = modes.add_parser("run", help="run a registered isolated job")
    run.add_argument("job")
    run.add_argument("--control", type=Path, required=True)
    run.add_argument("--request-id")
    for mode in ("preflight", "graph", "verify"):
        command = modes.add_parser(mode)
        command.add_argument("--profile", required=True, type=Path)
        command.add_argument("--trust-host", action="store_true", help="allow unsandboxed trusted commands")
        if mode == "verify":
            command.add_argument("--repo", required=True, type=Path)
            command.add_argument("--base", required=True)
            command.add_argument("--output", required=True, type=Path, help="new private run directory")
            source = command.add_mutually_exclusive_group(required=True)
            source.add_argument("--candidate")
            source.add_argument("--patch", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.mode == "spec":
            result = import_spec(args.document)
            ok = not any(x["category"] == "unresolved" for x in result["findings"])
        elif args.mode in ("preflight", "graph"):
            p = external_policy(args, {"base": "0"*40, "candidate": "1"*40})
            loop._validate(p)
            result = {**verification.admission(p), "approval_sha256": verification.approval(p)}
            ok = not result["issues"]
            if args.mode == "graph":
                result = verification.graph(p)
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
