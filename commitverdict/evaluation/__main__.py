"""Inspect or run the synthetic evaluation corpus without a model or network."""
import argparse
import json
from pathlib import Path

from .cases import CASES
from .corpus import audit, export_case, fingerprint
from .paired import compare_reports
from .runner import compare, run_paired


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="commitverdict evaluate", description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    modes.add_parser("list", help="list IDs, task descriptions and fixture digests")
    modes.add_parser("verify", help="verify the built-in negative and positive controls")
    export = modes.add_parser("export", help="create a fresh executor fixture")
    export.add_argument("case", choices=tuple(case.id for case in CASES))
    export.add_argument("directory", type=Path)
    run = modes.add_parser("run", help="compare the two deterministic controls via the real controller")
    run.add_argument("--case", action="append", choices=tuple(case.id for case in CASES),
                     help="select a case (repeatable); runs all cases by default")
    paired = modes.add_parser("run-paired", help="run both controls per case in alternating AB/BA order and compare")
    paired.add_argument("--case", action="append", choices=tuple(case.id for case in CASES),
                        help="select a case (repeatable, no duplicates); runs all cases by default")
    pair = modes.add_parser("compare", help="pair trials from saved reports by identical case and fixture")
    pair.add_argument("left", type=Path)
    pair.add_argument("right", type=Path)
    pair.add_argument("--left-config", required=True)
    pair.add_argument("--right-config", required=True)
    registered = modes.add_parser(
        "run-registered", help="preflight (default) or execute a reviewed registered native A/B plan")
    registered.add_argument("--control", type=Path, required=True, help="trusted operator control directory")
    registered.add_argument("--manifest", type=Path, required=True, help="trusted v1 manifest of cases and job names")
    registered.add_argument("--execute", metavar="PLAN_SHA256",
                            help="explicitly execute the plan with this preflight digest, which the operator has "
                                 "already reviewed and approved; not a substitute for that approval")
    trends = modes.add_parser(
        "failure-trends", help="summarize failures recurring across distinct terminal runs (read-only)")
    trends.add_argument("--control", type=Path, required=True, help="MCP control directory containing runs/")
    suggestion = modes.add_parser("skill-suggest", help="draft a skill update from repeated verified failures")
    suggestion.add_argument("--control", type=Path, required=True)
    suggestion.add_argument("--store", type=Path, required=True, help="operator-selected skill archive")
    suggestion.add_argument("--skill", required=True)
    suggestion.add_argument("--base", required=True, help="archived skill SHA-256")
    suggestion.add_argument("--policy", required=True, help="approved controller policy SHA-256")
    suggestion.add_argument("--min-runs", type=int, default=2)
    suggestion.add_argument("--stage", action="store_true", help="archive the deterministic candidate, never activate it")
    usage = modes.add_parser("usage-report", help="show controller and Hermes usage side by side (read-only)")
    usage.add_argument("--receipt", type=Path, help="version 1 or 2 verification receipt or controller state JSON")
    usage.add_argument("--hermes-ledger", type=Path, help="optional local Hermes usage.sqlite3 path")
    usage.add_argument("--operator-observations", type=Path, help="optional intervention counts bound to controller state")
    usage.add_argument("--run-id", help="optional run UUID for unshared Hermes launch requests")
    modes.add_parser("rehearse-go-hybrid", help="verify Go cloud/hybrid evidence with offline fixtures")
    modes.add_parser("interlocks", help="run five offline v2 semantic mutation controls")
    modes.add_parser("recursive-cegis", help="show bounded recursive search preserving previous invariants offline")
    args = parser.parse_args(argv)
    if args.action == "recursive-cegis":
        from .recursive_cegis import run as run_recursive
        result = run_recursive()
        print(json.dumps(result, indent=2))
        return 0 if result["passed"] else 1
    if args.action == "interlocks":
        from .interlocks import run as run_interlocks
        result = run_interlocks()
        print(json.dumps(result, indent=2))
        return 0 if result["passed"] else 1
    if args.action == "rehearse-go-hybrid":
        from .go_hybrid_control import rehearse
        try:
            print(json.dumps(rehearse(), indent=2, sort_keys=True))
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        return 0
    if args.action == "usage-report":
        from .usage_report import build_report
        if args.receipt is None and args.hermes_ledger is None:
            parser.error("provide --receipt, --hermes-ledger, or both")
        if args.operator_observations is not None and args.receipt is None:
            parser.error("--operator-observations requires --receipt with controller state")
        if args.run_id is not None:
            from uuid import UUID
            try:
                if str(UUID(args.run_id)) != args.run_id:
                    raise ValueError
            except ValueError:
                parser.error("--run-id must be a canonical run UUID")
        result = build_report(receipt=args.receipt, hermes_ledger=args.hermes_ledger, run_id=args.run_id,
                              operator_observations=args.operator_observations)
        print(json.dumps(result, indent=2, sort_keys=True))
        observations_valid = (args.operator_observations is None or
            result["controller"].get("attempt_metering", {}).get("operator_interventions", {}).get("status")
            in ("complete", "partial", "unknown", "not_observed"))
        return int(not observations_valid or any(result[s]["status"] == "unavailable" for s in ("controller", "hermes")))
    if args.action == "skill-suggest":
        from ..skill_versions import StoreError
        from .failure_trends import TrendError
        from .skill_suggestions import SuggestionError, propose_from_history
        try:
            result = propose_from_history(args.control, args.store, args.skill, args.base, args.policy,
                                          stage=args.stage, min_runs=args.min_runs)
        except (StoreError, TrendError, SuggestionError) as exc:
            parser.error(str(exc))
        except OSError:
            parser.error("could not access the local control directory or archive")
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    if args.action == "failure-trends":
        from .failure_trends import TrendError, summarize
        try:
            result = summarize(args.control)
        except TrendError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    if args.action == "run-registered":
        from .registered import PlanError, execute, preflight
        try:
            if args.execute is None:
                print(json.dumps(preflight(args.control, args.manifest), indent=2, sort_keys=True))
                return 0
            result, code = execute(args.control, args.manifest, args.execute)
        except PlanError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return code
    if args.action == "compare":
        try:
            left = json.loads(args.left.read_text(encoding="utf-8"))
            right = json.loads(args.right.read_text(encoding="utf-8"))
            result = compare_reports(left, right, args.left_config, args.right_config)
        except (OSError, ValueError, RecursionError) as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    if args.action == "run-paired":
        if args.case is not None and len(set(args.case)) != len(args.case):
            parser.error("duplicate --case selection")
        result = run_paired([case for case in CASES if args.case is None or case.id in args.case])
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["controls_passed"] else 1
    if args.action == "run":
        selected = [case for case in CASES if args.case is None or case.id in args.case]
        result = compare(selected)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["controls_passed"] else 1
    if args.action == "export":
        case = next(case for case in CASES if case.id == args.case)
        try:
            export_case(case, args.directory)
        except OSError as exc:
            parser.error(str(exc))
        return 0
    if args.action == "list":
        for case in CASES:
            print(json.dumps({"id": case.id, "task": case.task,
                              "fixture_sha256": fingerprint(case)}, sort_keys=True))
        return 0
    rows = [audit(case) for case in CASES]
    for row in rows:
        print(json.dumps(row, sort_keys=True))
    return 0 if all(row["verified"] for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
