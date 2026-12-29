"""Run an operator-provisioned .NET suite, requiring fresh nonempty evidence."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import xml.etree.ElementTree as ET


def properties(path, prefix):
    """Use the fully qualified method name prefix in an operator-owned TRX test assembly."""
    doc = ET.parse(path)
    tests = {}
    for test in doc.findall(".//{*}UnitTest"):
        method = test.find("{*}TestMethod")
        if method is not None and test.get("id"):
            tests[test.get("id")] = method.get("className", "") + "." + method.get("name", "")
    expected = {key for key, name in tests.items() if name.startswith(prefix)}
    results = doc.findall(".//{*}UnitTestResult")
    if not expected or not expected <= {x.get("testId") for x in results}:
        return 3
    return 0 if all(x.get("outcome") == "Passed" for x in results) else 1


def mutations(path, minimum):
    """Conservative kill rate. Timeouts and unrecognised outcomes never count as kills."""
    files = json.loads(path.read_text())["files"]
    states = [m["status"] for entry in files.values() for m in entry["mutants"]]
    if not states or set(states) - {"Killed", "Survived", "NoCoverage"}:
        return 3
    return 0 if 100 * states.count("Killed") >= minimum * len(states) else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("fscheck", "stryker"))
    parser.add_argument("runner", type=Path, help="absolute operator executable receiving source and report path")
    parser.add_argument("--prefix", help="fully qualified property test name prefix")
    parser.add_argument("--minimum", type=int, default=100)
    args = parser.parse_args()
    if not args.runner.is_absolute() or not 1 <= args.minimum <= 100:
        parser.error("absolute runner and percentage from 1 to 100 required")
    if args.mode == "fscheck" and not args.prefix:
        parser.error("fscheck requires --prefix")
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / ("result.trx" if args.mode == "fscheck" else "mutation-report.json")
        try:
            result = subprocess.run([str(args.runner), os.getcwd(), str(report)], cwd=folder)
            if result.returncode not in (0, 1):
                return 2
            if report.is_symlink() or not report.is_file() or report.stat().st_size > 16 * 1024 * 1024:
                return 3
            status = properties(report, args.prefix) if args.mode == "fscheck" else mutations(report, args.minimum)
            return 2 if result.returncode and not status else status
        except (KeyError, ValueError, OSError, ET.ParseError, TypeError, AttributeError):
            return 2


if __name__ == "__main__":
    raise SystemExit(main())
