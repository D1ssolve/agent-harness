"""List or self-check the synthetic task corpus without a model or network."""
import argparse
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from textwrap import indent
import unittest

from .cases import CASES, Case


def render_checks(assertions: str) -> str:
    return (
        "import unittest\nfrom solution import *\n\n"
        "class Acceptance(unittest.TestCase):\n"
        "    def test_behavior(self):\n" + indent(assertions, " " * 8) + "\n"
    )


def candidate_files(case: Case) -> dict[str, str]:
    """Only these files, plus the task description, belong in an executor fixture."""
    return {"solution.py": case.buggy + "\n", "test_visible.py": render_checks(case.visible)}


def fingerprint(case: Case) -> str:
    payload = json.dumps([case.id, case.task, candidate_files(case), case.reference,
                          render_checks(case.held_out)], sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()


def run_builtin_fixture(source: str, assertions: str) -> str:
    # Only checked-in fixture strings reach this function, never model output.
    namespace = {"unittest": unittest}
    exec(compile(source, "fixture_solution", "exec"), namespace)
    test = render_checks(assertions).split("\n\n", 1)[1]
    exec(compile(test, "fixture_acceptance", "exec"), namespace)
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(namespace["Acceptance"])
    result = unittest.TextTestRunner(stream=StringIO()).run(suite)
    if result.errors:
        # Imports, syntax bugs and crashes in the fixture aren't valid negative controls.
        return "error"
    return "pass" if result.wasSuccessful() else "fail"


def audit(case: Case) -> dict[str, str | bool]:
    checks = {
        "base_visible": run_builtin_fixture(case.buggy, case.visible),
        "base_held_out": run_builtin_fixture(case.buggy, case.held_out),
        "reference_visible": run_builtin_fixture(case.reference, case.visible),
        "reference_held_out": run_builtin_fixture(case.reference, case.held_out),
    }
    return {"id": case.id, "fixture_sha256": fingerprint(case), **checks,
            "verified": list(checks.values()) == ["pass", "fail", "pass", "pass"]}


def export_case(case: Case, target: Path) -> None:
    target.mkdir(exist_ok=False)
    for name, contents in candidate_files(case).items():
        (target / name).write_text(contents, encoding="utf-8")
    (target / "TASK.md").write_text(
        case.task + "\n\nEdit only solution.py. Keep the visible checks.\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    modes.add_parser("list", help="list IDs, task descriptions and fixture digests")
    modes.add_parser("verify", help="verify the built-in negative and positive controls")
    export = modes.add_parser("export", help="create a fresh executor fixture")
    export.add_argument("case", choices=tuple(case.id for case in CASES))
    export.add_argument("directory", type=Path)
    args = parser.parse_args(argv)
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
