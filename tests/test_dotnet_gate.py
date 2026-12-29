from pathlib import Path
import json
import runpy
import sys
import tempfile
import unittest
import subprocess


GATE = Path(__file__).resolve().parents[1] / "integrations/dotnet/gate.py"
MODULE = runpy.run_path(str(GATE))


class DotnetEvidenceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / "report"

    def test_requires_requested_property_test_results(self):
        doc = ('<TestRun xmlns="urn:example"><UnitTest id="1">'
               '<TestMethod className="Payments.Properties" name="Replay" /></UnitTest>'
               '<UnitTestResult testId="1" outcome="Passed" /></TestRun>')
        self.file.write_text(doc)
        self.assertEqual(MODULE["properties"](self.file, "Payments.Properties."), 0)
        self.assertEqual(MODULE["properties"](self.file, "Other."), 3)
        self.file.write_text(doc.replace("Passed", "Failed"))
        self.assertEqual(MODULE["properties"](self.file, "Payments.Properties."), 1)
        self.file.write_text(doc.replace('testId="1"', 'testId="2"'))
        self.assertEqual(MODULE["properties"](self.file, "Payments.Properties."), 3)

    def test_mutations_no_empty_success(self):
        for outcomes, status in [([], 3), (["Killed", "Timeout"], 3), (["Killed", "Survived"], 1),
                                 (["NoCoverage"], 1), (["Killed"], 0)]:
            self.file.write_text(json.dumps({"files": {"A.cs": {"mutants": [{"status": s} for s in outcomes]}}}))
            self.assertEqual(MODULE["mutations"](self.file, 90), status)

    def test_runner_must_produce_a_fresh_report(self):
        runner = self.file.with_name("runner")
        runner.write_text("#!/bin/sh\nexit 0\n")
        runner.chmod(0o700)
        command = [sys.executable, "-I", str(GATE), "stryker", str(runner)]
        self.assertEqual(subprocess.run(command).returncode, 3)
        runner.write_text("""#!/bin/sh
printf '%s' '{"files":{"A":{"mutants":[{"status":"Killed"}]}}}' > "$2"
""")
        self.assertEqual(subprocess.run(command).returncode, 0)
