import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid

from commitverdict import skill_versions
from commitverdict.controller.loop import Gate, Policy, Route, run
from commitverdict.evaluation.failure_trends import TrendError
from commitverdict.evaluation.skill_suggestions import SuggestionError, propose_from_history

POLICY = "a" * 64
OTHER = "b" * 64
SECRET = "not-allowed-in-draft-or-report"
BASE = b"---\nname: demo\ndescription: Intro\n---\n\n# Example\n\nFollow the task contract.\n"


class SkillSuggestionsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.control = self.root / "control"
        self.runs = self.control / "runs"
        self.runs.mkdir(parents=True)
        self.active = self.root / "skills" / "demo" / "SKILL.md"
        self.active.parent.mkdir(parents=True)
        self.active.write_bytes(BASE)
        self.store = self.root / "skills" / "archive"
        self.base = skill_versions.snapshot(str(self.store), "demo", str(self.active))

    def fixture(self, marker, *, policy=POLICY, phase="executor", code="invalid_response_json",
                status="exhausted", attempts=1, check=None):
        f = {"phase": phase, "code": code, "feedback": SECRET, "check": check}
        return {"status": status, "task": SECRET, "marker": marker, "verification_receipt": {
                "version": 1, "decision": status, "policy_sha256": policy, "attempts": [{"failure": f}] * attempts}}

    def put(self, state):
        folder = self.runs / str(uuid.uuid4()) / "run"
        folder.mkdir(parents=True)
        (folder / "state.json").write_text(json.dumps(state))

    def suggest(self, **kwargs):
        return propose_from_history(self.control, self.store, "demo", self.base, POLICY, **kwargs)

    def test_dedup_counts_distinct_terminal_runs_of_pinned_policy_only(self):
        first = self.fixture(1, attempts=4)
        self.put(first)
        self.put(first)
        self.put(self.fixture(2, policy=OTHER))
        self.put(self.fixture(3, status="running"))
        self.assertEqual(self.suggest()["status"], "no_proposal")
        self.put(self.fixture(4))
        result = self.suggest()
        self.assertEqual(result["status"], "preview")
        self.assertEqual(result["runs_considered"], 2)
        self.assertEqual(result["evidence"], [{"stage": "executor", "reason": "invalid_response_json", "runs": 2}])
        self.assertEqual(skill_versions.list_candidates(str(self.store), "demo"), [])

    def test_provider_unavailability_and_unknown_gates_do_not_create_skills(self):
        for i in range(3):
            self.put(self.fixture(i, code="provider_auth"))
            self.put(self.fixture(i, phase="gate", code="unknown", check="private-ref"))
        self.assertEqual(self.suggest(stage=True)["status"], "no_proposal")
        self.assertEqual(skill_versions.list_candidates(str(self.store), "demo"), [])

    def test_preview_matches_idempotent_archive_without_activating_or_echoing(self):
        self.put(self.fixture(1))
        self.put(self.fixture(2))
        preview = self.suggest()
        self.put(self.fixture(3))
        staged = self.suggest(stage=True)
        self.assertEqual(staged["candidate"], preview["candidate"])
        self.assertEqual(staged["candidate"], self.suggest(stage=True)["candidate"])
        self.assertEqual(self.active.read_bytes(), BASE)
        self.assertEqual(skill_versions.list_candidates(str(self.store), "demo"),
                         [(self.base, staged["candidate"])])
        out = self.root / "candidate.md"
        skill_versions.export(str(self.store), "demo", staged["candidate"], str(out))
        self.assertTrue(out.read_bytes().startswith(BASE))
        self.assertIn(b"Return exactly one complete JSON", out.read_bytes())
        self.assertNotIn(SECRET.encode(), out.read_bytes())
        self.assertNotIn(SECRET, json.dumps(staged))

    def test_bad_policy_and_threshold_are_rejected(self):
        with self.assertRaises(TrendError):
            propose_from_history(self.control, self.store, "demo", self.base, "oops")
        with self.assertRaises(TrendError):
            propose_from_history(self.control, self.store, "demo", self.base, None)
        with self.assertRaises(SuggestionError):
            self.suggest(min_runs=1)

    def test_end_to_end_real_scope_rejections_generate_archived_cli_candidate(self):
        repo = self.root / "repo"
        repo.mkdir()
        (repo / "allowed.txt").write_text("keep")
        for args in (("init", "-q"), ("add", "allowed.txt"), ("commit", "-qm", "fixture")):
            subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture",
                            "-c", "user.email=fixture@example.invalid", *args], check=True, cwd=repo)
        author = (sys.executable, "-I", "-c",
                  "from pathlib import Path;Path('outside.txt').write_text('unapproved output')")
        check = (sys.executable, "-I", "-c", "pass")
        policy = Policy((Route("synthetic", author),), (Gate("test", check),), Gate("review", check),
                        ("allowed.txt",), max_attempts=1)
        for _ in range(2):
            folder = self.runs / str(uuid.uuid4())
            folder.mkdir()
            state = run(repo, folder / "run", policy)
            receipt = state["verification_receipt"]
            self.assertNotEqual(receipt["decision"], "accepted")
            self.assertEqual(receipt["attempts"][0]["failure"]["code"], "scope_violation")
        cli = [sys.executable, "-m", "commitverdict.evaluation", "skill-suggest",
               "--control", str(self.control), "--store", str(self.store), "--skill", "demo",
               "--base", self.base, "--policy", receipt["policy_sha256"], "--stage"]
        result = json.loads(subprocess.check_output(cli, text=True, timeout=20))
        self.assertEqual(result["status"], "staged")
        self.assertEqual(result["evidence"], [{"stage": "candidate", "reason": "scope_violation", "runs": 2}])
        self.assertEqual(self.active.read_bytes(), BASE)
        self.assertEqual(skill_versions.list_candidates(str(self.store), "demo"),
                         [(self.base, result["candidate"])])
