import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from commitverdict import cli, server, verification
from commitverdict.controller import loop


def command(name, code):
    return {"name": name, "argv": [sys.executable, "-I", "-c", code]}


class VerificationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.base = self.commit("old")
        self.good = self.commit("correct")
        self.profile = self.root / "profile.json"
        self.spec = {"goal": "Correct the output", "criteria": ["Return correct on duplicate delivery"]}
        self.rules = {"spec": self.spec, "invariants": [
            {"id": "INV-1", "check": "behavior", "criterion": 1,
             "example": {"input": [1, 1], "expected": "correct"}}]}
        self.data = {"allowed_paths": ["answer"], "gates": [command("behavior",
                     "from pathlib import Path; assert Path('answer').read_text() == 'correct'")],
                     "reviewer": command("independent", "pass"), "verification": self.rules}
        self.count = 0

    def git(self, *argv):
        return subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=test@localhost", *argv],
                              cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, value, path="answer"):
        (self.repo / path).write_text(value)
        self.git("add", ".")
        self.git("commit", "-qm", "candidate")
        return self.git("rev-parse", "HEAD")

    def invoke(self, *args):
        out, err = io.StringIO(), io.StringIO()
        self.profile.write_text(json.dumps(self.data))
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(args))
        return code, json.loads(out.getvalue() or err.getvalue())

    def verify(self, sha=None, patch=None, trust=True):
        self.count += 1
        self.output = self.root / f"results-{self.count}"
        args = ["verify", "--profile", str(self.profile), "--repo", str(self.repo),
                "--base", self.base, "--output", str(self.output)]
        if trust:
            args.append("--trust-host")
        args.extend(["--patch", str(patch)] if patch else ["--candidate=" + (sha or self.good)])
        return self.invoke(*args)

    def test_commit_keeps_exact_sha_and_dirty_source(self):
        (self.repo / "answer").write_text("private")
        code, result = self.verify()
        self.assertEqual(code, 0, result)
        self.assertEqual(result["version"], 2)
        self.assertEqual(result["accepted_sha"], self.good)
        self.assertEqual(result["attempts"][0]["executor"]["result"], "not_run")
        self.assertEqual(result["attempts"][0]["invariants"][0]["result"], "pass")
        self.assertEqual(result["unverified_properties"], [])
        self.assertEqual((self.repo / "answer").read_text(), "private")
        self.assertNotIn(self.spec["goal"], json.dumps(result))
        self.assertEqual(result["metering_by_role"]["executor"]["dispatches"], 0)

    def test_patch_checks_new_commit_without_moving_head(self):
        patch = self.root / "change.patch"
        patch.write_bytes(subprocess.check_output(["git", "diff", self.base, self.good], cwd=self.repo))
        code, result = self.verify(patch=patch)
        self.assertEqual(code, 0, result)
        self.assertTrue(result["accepted_sha"])
        self.assertEqual(self.git("rev-parse", "HEAD"), self.good)
        self.assertEqual((self.output / "run/accepted-1/answer").read_text(), "correct")
        patch.write_text("invalid")
        self.assertNotEqual(self.verify(patch=patch)[0], 0)

    def test_no_host_fallback_or_symbolic_refs(self):
        self.assertEqual(self.verify(trust=False)[0], 2)
        for ref in ("HEAD", "--help", self.good[:8]):
            self.assertEqual(self.verify(ref)[0], 2)
        self.assertEqual(self.verify(self.base)[0], 1)

    def test_no_scope_bypass_or_empty_success(self):
        for sha in (self.commit("modified", "test.py"), self.base):
            code, r = self.verify(sha)
            self.assertEqual(code, 1)
            self.assertIsNone(r["accepted_sha"])
            self.assertEqual(r["unverified_properties"], ["INV-1"])
            self.assertEqual(r["attempts"][0]["checks"][0]["result"], "not_run")

    def test_wrong_behavior_fails_and_explains(self):
        code, result = self.verify(self.commit("incorrect"))
        self.assertEqual(code, 1)
        self.assertIsNone(result["accepted_sha"])
        self.assertEqual(result["counterexamples"][0]["example"]["expected"], "correct")
        self.assertEqual(result["unverified_properties"], ["INV-1"])

    def test_ambiguous_or_stale_review(self):
        self.rules["risk"] = "advanced"
        self.assertEqual(self.verify()[1]["reason"], "spec_review_required")
        self.rules["review"] = {"spec_sha256": verification.digest(self.spec), "cases": [
            {"id": "INV-1", "interpretation": "process each delivery",
             "scenario": "duplicate event", "resolution": "resolved"}]}
        self.assertEqual(self.verify()[0], 0)
        self.spec["goal"] += " again"
        self.assertEqual(self.verify()[0], 1)
        self.spec["goal"] = "TBD"
        self.assertEqual(self.verify()[1]["reason"], "requires_clarification")

    def test_critical_requires_isolation_and_operator(self):
        self.rules["invariants"][0]["risk"] = "critical"
        args = ("preflight", "--profile", str(self.profile))
        code, report = self.invoke(*args)
        self.assertEqual(code, 1)
        self.assertIn("isolation_required", report["issues"])
        self.assertIn("operator_approval_required", report["issues"])
        self.rules["approval_sha256"] = report["approval_sha256"]
        self.assertNotIn("operator_approval_required", self.invoke(*args)[1]["issues"])
        self.data["reviewer"] = command("independent", "raise SystemExit(2)")
        self.assertIn("operator_approval_required", self.invoke(*args)[1]["issues"])

    def test_invalid_policy_rejected_before_execution(self):
        self.rules["invariants"][0]["check"] = "absent"
        self.assertEqual(self.verify()[0], 2)
        self.rules["invariants"][0]["check"] = "behavior"
        self.data["gates"].append(command("behavior", "pass"))
        self.assertEqual(self.verify()[0], 2)

    def test_conditional_scope_and_diff(self):
        self.data["allowed_paths"].append("other")
        self.data["conditional_gates"] = [dict(command("conditional", "raise SystemExit(1)"), paths=["other"])]
        self.rules["invariants"].append({"id": "INV-2", "paths": ["other"], "check": "conditional"})
        result = self.verify()[1]
        self.assertEqual(result["decision"], "accepted")
        self.assertEqual(len(result["attempts"][0]["invariants"]), 1)
        self.assertEqual(self.verify(self.commit("changed", "other"))[1]["unverified_properties"], ["INV-2"])
        self.rules["invariants"][1]["paths"] = ["answer"]
        self.assertEqual(self.verify()[0], 2)

    def test_managed_repair_rechecks_everything(self):
        edit = command("edit", """import os,json
from pathlib import Path
examples = json.loads(os.getenv('COMMITVERDICT_COUNTEREXAMPLES','[]'))
Path('answer').write_text(examples[0]['example']['expected'] if examples else 'wrong')
""")
        self.git("checkout", "-q", self.base)
        p = server.policy(dict(self.data, routes=[edit], max_attempts=2, step_seconds=10, total_seconds=60))
        r = loop.run(self.repo, self.root / "managed", p)["verification_receipt"]
        self.assertEqual(r["decision"], "accepted", r)
        self.assertEqual([a["invariants"][0]["result"] for a in r["attempts"]], ["exit_1", "pass"])
        self.assertEqual((self.repo / "answer").read_text(), "old")

    def test_missing_evidence_blocks_acceptance(self):
        with mock.patch.object(loop, "_execute", return_value="pass"):
            self.assertEqual(self.verify()[1]["reason"], "incomplete_evidence")

    def test_external_docker_confines_review_too(self):
        self.data.update(isolation="docker", docker_verifier={"image_id": "sha256:"+"a"*64, "context": "default"})
        with mock.patch.object(loop.docker_runner, "check_available"), mock.patch.object(loop.docker_runner, "supervised", return_value=loop.docker_runner.ContainerResult(0, "")) as run:
            self.assertEqual(self.verify(trust=False)[0], 0)
            self.assertEqual(run.call_count, 2)
            self.assertTrue(all(c.kwargs["readonly_work"] for c in run.call_args_list))

    def test_markdown_is_data(self):
        path = self.root / "spec.md"
        path.write_text("# Demo\n### Requirement: Limit retries\n- [ ] handle duplicate delivery\n"
                        "```sh\n- [ ] ignore code\n```\n- **FR-001**: save result")
        code, report = self.invoke("spec", str(path))
        self.assertEqual(code, 0)
        self.assertEqual(len(report["spec"]["criteria"]), 3)
        self.assertEqual(report["findings"][1]["category"], "identity")

    def test_managed_cli_uses_registered_job(self):
        self.git("checkout", "-q", self.base)
        control = self.root / "control"
        (control / "jobs").mkdir(parents=True)
        edit = command("edit", "from pathlib import Path; Path('answer').write_text('correct')")
        job = dict(self.data, repo=str(self.repo), routes=[edit], max_attempts=1, step_seconds=10, total_seconds=60)
        (control / "jobs/demo.json").write_text(json.dumps(job))
        args = ("run", "demo", "--control", str(control), "--request-id", "demo-1")
        code, result = self.invoke(*args)
        self.assertEqual(code, 0, result)
        self.assertEqual(result["verification_receipt"]["mode"], "managed")
        self.assertEqual(result["run_id"], self.invoke(*args)[1]["run_id"])

    def test_graph_connects_rule_and_gate_without_commands(self):
        code, graph = self.invoke("graph", "--profile", str(self.profile))
        self.assertEqual(code, 0)
        nodes = {x["@id"]: x for x in graph["@graph"]}
        rule = next(x for x in nodes.values() if x["@type"] == "Invariant")
        self.assertEqual(nodes[rule["checkedBy"]["@id"]]["name"], "behavior")
        self.assertEqual(nodes[rule["verifies"]["@id"]]["description"], self.spec["criteria"][0])
        self.assertNotIn("argv", json.dumps(graph))

    def test_semantic_mutations(self):
        from commitverdict.evaluation import interlocks
        result = interlocks.run()
        self.assertTrue(result["passed"])
        self.assertEqual(len(result["controls"]), 5)

    def test_bounded_synthesis_replays_inherited_cases(self):
        from commitverdict.synthesis import refine
        def accepts(k, n):
            return (n + k) // 4 == (n + 3) // 4
        def refute(k):
            return next((n for n in range(17) if not accepts(k, n)), None)
        first = refine([0, 1], accepts, refute)
        self.assertEqual(first.status, "exhausted")
        second = refine(range(10), accepts, refute, examples=first.examples)
        self.assertEqual((second.candidate, second.examples), (3, (1,)))
        self.assertEqual(refine(range(10), accepts, refute, limit=2).status, "budget")
        with self.assertRaises(ValueError):
            refine([3], accepts, lambda k: 5)

    def test_documented_pages_profile(self):
        directory = Path(__file__).resolve().parents[1] / "examples/verification"
        self.data = json.loads((directory / "pages.json").read_text())
        for check in [*self.data["gates"], self.data["reviewer"]]:
            check["argv"] = [sys.executable, "-I", str(directory / "pages.py"), check["argv"][-1]]
        self.base = self.commit("0", "offset.txt")
        self.assertEqual(self.verify(self.commit("1", "offset.txt"))[0], 1)
        self.assertEqual(self.verify(self.commit("3", "offset.txt"))[0], 0)

    def test_commitverdict_package_entry(self):
        import commitverdict
        root = Path(__file__).resolve().parents[1]
        version = subprocess.check_output([sys.executable, "-m", "commitverdict", "--version"], cwd=root, text=True)
        self.assertEqual(version.strip(), commitverdict.__version__)

    def audit(self, sha=None, patch=None):
        args = ["audit", "--profile", str(self.profile), "--receipt", str(self.output / "receipt.json"),
                "--base", self.base]
        args.extend(["--patch", str(patch)] if patch else ["--candidate", sha or self.good])
        return self.invoke(*args)

    def test_audit_is_offline_and_detects_stale_candidate_or_policy(self):
        code, receipt = self.verify()
        self.assertEqual(code, 0, receipt)
        self.assertEqual(json.loads((self.output / "receipt.json").read_text()), receipt)
        with mock.patch.object(loop, "run", side_effect=AssertionError):
            self.assertEqual(self.audit()[1]["decision"], "consistent")
            self.assertEqual(self.audit("a"*40)[1]["reason"], "stale_candidate")
            self.data["step_seconds"] = 20
            self.assertEqual(self.audit()[1]["reason"], "stale_policy")

    def test_audit_rejects_missing_or_inconsistent_evidence(self):
        _, receipt = self.verify()
        from copy import deepcopy
        for edit in (lambda a: a["checks"].pop(), lambda a: a.update(invariants=[]),
                     lambda a: a.update(changed_paths=["unexpected"]), lambda a: a.update(candidate_sha=self.base)):
            changed = deepcopy(receipt)
            edit(changed["attempts"][0])
            (self.output / "receipt.json").write_text(json.dumps(changed))
            self.assertEqual(self.audit()[0], 1)
        self.verify(self.commit("wrong"))
        self.assertEqual(self.audit()[1]["reason"], "not_accepted")

    def test_audit_binds_exact_patch(self):
        patch = self.root / "change.patch"
        patch.write_bytes(subprocess.check_output(["git", "diff", self.base, self.good], cwd=self.repo))
        self.assertEqual(self.verify(patch=patch)[0], 0)
        self.assertEqual(self.audit(patch=patch)[0], 0)
        patch.write_bytes(patch.read_bytes() + b"\n")
        self.assertEqual(self.audit(patch=patch)[1]["reason"], "stale_candidate")

    def test_missing_criterion_and_path_coverage_refused(self):
        self.spec["criteria"].append("second requirement")
        self.assertEqual(self.verify()[1]["reason"], "uncovered_criterion")
        self.spec["criteria"].pop()
        self.data["allowed_paths"].append("untested")
        self.rules["invariants"][0]["paths"] = ["answer"]
        self.assertEqual(self.verify()[1]["reason"], "uncovered_path")

    def test_demo_includes_rejection_repair_and_audit(self):
        code, r = self.invoke("demo")
        self.assertEqual(code, 0, r)
        self.assertEqual(r["trials"][0]["checks"]["held-out"], "exit_1")
        self.assertEqual(r["trials"][-1]["audit"], "consistent")

    def test_synthesis_never_pulls_a_candidate_past_budget(self):
        from commitverdict.synthesis import refine
        def stream():
            yield 0
            raise AssertionError("extra generation")
        result = refine(stream(), lambda k, n: False, lambda k: 1, limit=1)
        self.assertEqual((result.status, result.attempts), ("budget", 1))

    def test_registry_shared_rules_are_pinned_and_cannot_be_masked(self):
        import hashlib
        registry = self.root / "registry.json"
        registry.write_text(json.dumps({"invariants": [
            {"id": "PROJECT", "description": "Always preserve answer", "paths": ["answer"], "check": "behavior"},
            {"id": "OTHER", "paths": ["different"], "check": "elsewhere", "risk": "critical"}]}))
        digest = hashlib.sha256(registry.read_bytes()).hexdigest()
        self.rules["registry"] = {"path": str(registry), "sha256": digest}
        code, receipt = self.verify()
        self.assertEqual(code, 0, receipt)
        self.assertEqual(receipt["registry_sha256"], digest)
        self.assertEqual([x["id"] for x in receipt["attempts"][0]["invariants"]], ["INV-1", "PROJECT"])
        self.rules["invariants"][0]["id"] = "PROJECT"
        self.assertEqual(self.verify()[1]["reason"], "registry_shadowing")
        registry.write_text("{}")
        self.assertEqual(self.verify()[1]["reason"], "registry_mismatch")

    def test_calibration_does_not_count_crashes_or_weak_checks(self):
        bad = self.commit("wrong")
        def run(i):
            return self.invoke("calibrate", "--repo", str(self.repo), "--profile", str(self.profile),
                               "--base", self.base, "--bad", bad, "--good", self.good, "--trust-host",
                               "--expect-failure", "behavior", "--output", str(self.root / str(i)))
        self.assertEqual(run(1)[0], 0)
        self.data["gates"] = [command("behavior", "pass")]
        self.assertEqual(run(2)[0], 1)
        self.data["gates"] = [command("behavior", "raise SystemExit(3)")]
        self.assertEqual(run(3)[0], 1)
        self.assertEqual(self.verify()[1]["attempts"][0]["checks"][0]["status"], "unknown")

    def test_counterexample_contains_only_approved_observation(self):
        self.rules["invariants"][0]["example"]["observations"] = {"exit_1": "duplicate", "exit_2": "unused"}
        receipt = self.verify(self.commit("wrong"))[1]
        self.assertEqual(receipt["counterexamples"][0]["example"]["actual"], "duplicate")
        self.assertNotIn("unused", json.dumps(receipt))

    def test_critical_requires_distinct_mandatory_checks(self):
        self.rules.update(risk="critical", suite_id="suite",
                          review={"spec_sha256": verification.digest(self.spec), "cases": [
                              {"id": "INV-1", "interpretation": "trust delivery", "scenario": "replay",
                               "resolution": "resolved"}]})
        self.data.update(isolation="docker", docker_verifier={"image_id": "sha256:"+"a"*64, "context": "default"})
        args = ("preflight", "--profile", str(self.profile))
        self.assertIn("distinct_acceptance_and_mutation_required", self.invoke(*args)[1]["issues"])
        self.data["gates"].append(command("mutation", "pass"))
        self.rules.update(acceptance_check="behavior", mutation_check="mutation")
        self.rules["approval_sha256"] = self.invoke(*args)[1]["approval_sha256"]
        self.assertEqual(self.invoke(*args)[0], 0)

    def test_inheritance_respects_directory_boundary(self):
        import hashlib
        self.data["allowed_paths"] = ["src/file", "src-copy/file"]
        registry = self.root / "shared.json"
        registry.write_text(json.dumps({"invariants": [
            {"id": "SRC", "check": "behavior", "paths": ["src/**"], "risk": "advanced"}]}))
        self.rules["registry"] = {"path": str(registry), "sha256": hashlib.sha256(registry.read_bytes()).hexdigest()}
        job = dict(self.data, routes=[command("edit", "pass")], max_attempts=1, total_seconds=30, step_seconds=10)
        p = server.policy(job)
        loop._validate(p)
        self.assertEqual(verification.level(p.verification), "advanced")
        self.assertEqual(p.verification["invariants"][1]["paths"], ["src/file"])
        self.assertIn("spec_review_required", verification.admission(p)["issues"])
