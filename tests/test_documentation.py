"""Keep the published Axiom entry points and offline walkthrough reproducible."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from harness import __version__


ROOT = Path(__file__).resolve().parents[1]


class DocumentationTests(unittest.TestCase):
    def test_handbook_links_and_examples(self):
        pages = set((ROOT / "docs").rglob("*.md")) | set(ROOT.glob("*.md"))
        pages.add(ROOT / "integrations/dotnet/README.md")
        pages.add(ROOT / "integrations/hermes/skills/omo-delegate/SKILL.md")
        navigation = {page: set() for page in pages}
        for page in sorted(pages):
            with self.subTest(page=page.relative_to(ROOT)):
                body = page.read_text(encoding="utf-8")
                for block in re.findall(r"^```json\n(.*?)^```$", body, re.M | re.S):
                    json.loads(block)
                prose = re.sub(r"^```[^\n]*\n.*?^```$", "", body, flags=re.M | re.S)
                for link in re.findall(r"\]\(([^)\s]+)\)", prose):
                    if link.startswith(("https://", "http://", "#")):
                        continue
                    path = (page.parent / link.partition("#")[0]).resolve()
                    self.assertTrue(path.is_relative_to(ROOT) and path.exists(), link)
                    if path in pages:
                        navigation[page].add(path)
                self.assertNotRegex(prose, r"\bpython3? -m harness(?:\.|\s)")
        seen = set()
        queue = [ROOT / "docs/README.md"]
        while queue:
            page = queue.pop()
            if page not in seen:
                seen.add(page)
                queue.extend(navigation[page] - seen)
        self.assertEqual(pages - seen, set(), "Unlinked documentation")
        for name in ("README.md", "README.ru.md"):
            body = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn(__version__, body)
            self.assertIn("python3 -m axiom demo", body)
            self.assertIn("(docs/README.md)", body)

    def test_external_walkthrough(self):
        text = (ROOT / "docs/project/VERIFICATION.md").read_text(encoding="utf-8")
        script, = re.findall(r"^```sh\n(.*?)^```$", text, re.M | re.S)
        with tempfile.TemporaryDirectory() as tmp:
            # Match the interpreter running the suite and avoid user Git settings.
            home = Path(tmp).resolve()
            (home / "python3").symlink_to(sys.executable)
            env = {"HOME": str(home), "TMPDIR": str(home), "GIT_CONFIG_NOSYSTEM": "1",
                   "GIT_CONFIG_GLOBAL": os.devnull, "PATH": str(home) + os.pathsep + os.environ["PATH"]}
            run = subprocess.run(["sh", "-c", script], cwd=ROOT, env=env, text=True,
                                 capture_output=True, timeout=120)
            self.assertEqual(run.returncode, 0, run.stderr)
            raw, marker, directory = run.stdout.rpartition("Private example directory: ")
            self.assertTrue(marker)
            work = Path(directory.strip()).resolve()
            self.assertTrue(work.is_relative_to(home))
            results = []
            while raw.strip():
                raw = raw.lstrip()
                item, end = json.JSONDecoder().raw_decode(raw)
                results.append(item)
                raw = raw[end:]
            admission, commit, patch, commit_audit, patch_audit, controls = results
            self.assertEqual(admission["issues"], [])
            self.assertEqual(commit["accepted_sha"], commit["requested_candidate"])
            self.assertTrue(patch["patch_sha256"])
            for folder, result, audit in (("first", commit, commit_audit), ("second", patch, patch_audit)):
                self.assertEqual(result["decision"], "accepted")
                self.assertEqual(audit["decision"], "consistent")
                self.assertEqual(audit["accepted_sha"], result["accepted_sha"])
                self.assertEqual(json.loads((work / folder / "receipt.json").read_text()), result)
            self.assertTrue(controls["passed"])
            self.assertEqual((controls["negative"], controls["positive"]), ("exit_1", "pass"))
