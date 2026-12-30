import hashlib
import json
import multiprocessing
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from dataclasses import asdict, replace
from pathlib import Path
from unittest import mock

from commitverdict.controller import isolation, loop
from commitverdict.controller.loop import (ConditionalGate, CostStop, Gate, Policy, Route, _admit_tokens,
                                    _metering_by_role, _receipt_failure, cancel, native_diagnostic, run, status)
from test_omo_chat import FAKE


def python(source):
    return (sys.executable, "-I", "-c", source)


def reporting(source, usage):
    """A step that writes usage to its metrics file, then runs source."""
    return python("import os; from pathlib import Path;"
                  f"Path(os.environ['COMMITVERDICT_METRICS_FILE']).write_text({json.dumps(usage)!r});" + source)


WRITE = python("from pathlib import Path; Path('value').write_text('42')")
CHECK = python("from pathlib import Path; assert Path('value').read_text() == '42'")


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / "source"
        self.folder = self.root / "job"
        self.git("init", "-q", str(self.repo), cwd=self.root)
        (self.repo / "value").write_text("0")
        self.git("add", "value")
        self.git("-c", "user.name=fixture", "-c", "user.email=fixture@localhost",
                 "-c", "core.hooksPath=/dev/null", "commit", "-qm", "baseline")
        self.policy = Policy((Route("local", WRITE),), (Gate("acceptance", CHECK),),
                             Gate("review", CHECK), ("value",), max_attempts=2,
                             step_seconds=3, total_seconds=30)

    def git(self, *args, cwd=None):
        return subprocess.check_output(["git", *args], cwd=cwd or self.repo).strip()

    def run_job(self, **changes):
        return run(self.repo, self.folder, replace(self.policy, **changes))

    def start_in_background(self, policy):
        proc = multiprocessing.get_context("spawn").Process(target=run,
                      args=(self.repo, self.folder, policy))
        proc.start()
        self.addCleanup(lambda: proc.kill() if proc.is_alive() else None)
        for _ in range(500):
            if (self.folder / "state.json").exists() and any(
                    e["stage"] == "executor" for e in status(self.folder)["events"]):
                return proc
            time.sleep(.02)
        self.fail("executor did not start")

    def test_accepts_verified_candidate_and_resumes_idempotently(self):
        s = self.run_job()
        self.assertEqual(s["status"], "accepted")
        self.assertEqual(self.git("show", s["commit"] + ":value", cwd=s["worktree"]), b"42")
        self.assertEqual((self.repo / "value").read_text(), "0")
        self.assertEqual(self.run_job(), s)
        self.assertTrue(any(e["stage"] == "review_result" and e["result"] == "pass"
                            for e in s["events"]))

    def test_bad_gate_and_review_each_roll_back(self):
        for role in ("gates", "reviewer"):
            with self.subTest(role=role):
                self.folder = self.root / role
                fail = Gate("rejection", python("exit(9)"))
                s = self.run_job(max_attempts=1, **{role: (fail,) if role == "gates" else fail})
                self.assertEqual(s["status"], "exhausted")
                self.assertIn("rejection/exit_9", s["reason"])
                self.assertFalse((self.folder / "attempt-1").exists())

    def test_scope_violation_escalates_from_clean_base(self):
        bad = Route("small", python("from pathlib import Path; Path('tests').touch()"))
        s = self.run_job(routes=(bad, self.policy.routes[0]))
        self.assertEqual((s["attempt"], s["escalations"], s["status"]), (2, 1, "accepted"))
        self.assertFalse((Path(s["worktree"]) / "tests").exists())
        self.assertIn("scope_violation", [e.get("reason") for e in s["events"]])

    def test_receipt_records_candidate_and_checks_by_attempt(self):
        fail_once = Gate("repeat", python("import os; assert os.environ['COMMITVERDICT_ATTEMPT'] == '2'"))
        same_name = replace(self.policy.gates[0], name="repeat")
        s = self.run_job(gates=(fail_once, same_name))
        receipt = status(self.folder)["verification_receipt"]
        self.assertEqual(receipt["version"], 1)
        self.assertEqual((receipt["decision"], receipt["base_sha"], receipt["policy_sha256"]),
                         ("accepted", self.git("rev-parse", "HEAD").decode(), s["policy"]))
        first, second = receipt["attempts"]
        self.assertRegex(first["candidate_sha"], r"^[0-9a-f]{40}$")
        self.assertEqual(first["rollback_reason"], "gate/repeat/exit_1")
        self.assertEqual([c["result"] for c in first["checks"]], ["exit_1", "not_run", "not_run"])
        self.assertEqual([c["result"] for c in second["checks"]], ["pass", "pass", "pass"])
        self.assertEqual(second["candidate_sha"], receipt["accepted_sha"])
        self.assertEqual(receipt["accepted_sha"], s["commit"])
        self.assertEqual(self.run_job(gates=(fail_once, same_name))["verification_receipt"], receipt)

    def test_conditional_gate_also_runs_when_a_watched_file_is_renamed(self):
        gate = ConditionalGate(Gate("no-risk-removal", python("assert __import__('pathlib').Path('value').exists()")),
                               ("value",))
        mover = Route("move", python("from pathlib import Path; Path('value').rename('other')"))
        state = self.run_job(routes=(mover,), gates=(Gate("base", python("pass")),),
                             allowed_paths=("value", "other"), conditional_gates=(gate,), max_attempts=1)
        self.assertEqual(state["reason"], "attempt_budget/gate/no-risk-removal/exit_1")
        self.assertIsNone(state["commit"])

    def test_rejects_conditional_gate_outside_allowed_scope(self):
        gate = ConditionalGate(Gate("strict", CHECK), ("unapproved",))
        with self.assertRaisesRegex(ValueError, "conditional gate paths"):
            self.run_job(conditional_gates=(gate,))

    def test_rejected_and_unstarted_checks_are_distinct(self):
        fail = Gate("review", python("exit(9)"))
        s = self.run_job(reviewer=fail, max_attempts=1)
        receipt = s["verification_receipt"]
        self.assertIsNone(receipt["accepted_sha"])
        self.assertEqual(receipt["decision"], "exhausted")
        attempt = receipt["attempts"][0]
        self.assertIsNotNone(attempt["candidate_sha"])
        self.assertEqual([c["result"] for c in attempt["checks"]], ["pass", "exit_9"])
        self.folder = self.root / "no-candidate"
        s = self.run_job(routes=(Route("worker", python("exit(36)")),), max_attempts=1)
        attempt = s["verification_receipt"]["attempts"][0]
        self.assertIsNone(attempt["candidate_sha"])
        self.assertEqual(attempt["executor"]["result"], "exit_36")
        self.assertEqual([c["result"] for c in attempt["checks"]], ["not_run", "not_run"])

    def test_native_provider_failure_is_reported_without_raw_text(self):
        account = self.root / "account"
        settings = account / ".omo" / "agent" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"defaultProvider": "fixture", "defaultModel": "chat"}))
        (account / "case").write_text("auth")
        binary = self.root / "omo"
        binary.write_text("#!" + sys.executable + "\n" + FAKE)
        binary.chmod(0o700)
        spec = self.root / "spec.json"
        spec.write_text(json.dumps({"task": "Change value to 42", "files": ["value"],
                                    "home": str(account), "binary": str(binary)}))
        adapter = Path(__file__).resolve().parents[1] / "commitverdict/controller/native_task.py"
        route = Route("omo-native-direct", (sys.executable, "-I", str(adapter), str(spec)))
        state = self.run_job(routes=(route,), max_attempts=3)
        self.assertEqual((state["reason"], state["attempt"]), ("native_stop/provider_auth", 1))
        self.assertEqual(state["metering"]["dispatches"], 1)
        attempt = state["verification_receipt"]["attempts"][0]
        self.assertEqual(attempt["executor"]["native_diagnostic"],
                         {"code": "provider_auth", "prompt_attempted": True})
        self.assertEqual(attempt["failure"], {"phase": "executor", "code": "provider_auth",
                                              "rollback_recorded": True, "next_action": "stopped"})
        self.assertEqual([c["result"] for c in attempt["checks"]], ["not_run", "not_run"])
        self.assertNotIn("SENSITIVE", (self.folder / "state.json").read_text())

        # Recreate a crash just after the executor result was persisted.
        state["status"] = "running"
        state["events"] = [e for e in state["events"] if e["stage"] not in ("rollback", "exhausted")]
        state.pop("verification_receipt")
        (self.folder / "state.json").write_text(json.dumps(state))
        resumed = self.run_job(routes=(route,), max_attempts=3)
        self.assertEqual((resumed["reason"], resumed["attempt"]), ("native_stop/provider_auth", 1))
        self.assertEqual(resumed["metering"]["dispatches"], 1)

        self.folder = self.root / "review-failure"
        state = self.run_job(reviewer=Gate("omo-diff-review", route.argv), max_attempts=3)
        self.assertEqual((state["reason"], state["attempt"]), ("native_stop/provider_auth", 1))
        self.assertEqual(state["metering"]["dispatches"], 2)
        attempt = state["verification_receipt"]["attempts"][0]
        self.assertEqual(attempt["executor"]["result"], "pass")
        self.assertNotIn("native_diagnostic", attempt["executor"])
        self.assertEqual(attempt["checks"][1],
                         {"role": "review", "name": "omo-diff-review", "result": "exit_21",
                          "native_diagnostic": {"code": "provider_auth", "prompt_attempted": True}})
        self.assertIsNone(state["commit"])
        self.assertNotIn("SENSITIVE", (self.folder / "state.json").read_text())

    def test_native_diagnostic_rejects_unknown_and_drops_untrusted_fields(self):
        self.assertIsNone(native_diagnostic({"code": "SENSITIVE raw text", "prompt_attempted": True}))
        self.assertIsNone(native_diagnostic({"code": ["provider_quota"], "prompt_attempted": True}))
        self.assertIsNone(native_diagnostic({"code": "provider_auth", "prompt_attempted": 1}))
        self.assertEqual(native_diagnostic({"code": "native_profile_write_denied",
                                            "prompt_attempted": False, "raw": "SENSITIVE"}),
                         {"code": "native_profile_write_denied", "prompt_attempted": False})

    def test_receipt_explains_fallback_only_after_next_executor_started(self):
        bad = Route("local", python("from pathlib import Path; Path('value').write_text('41')"))
        good = Route("fallback", WRITE)
        state = self.run_job(routes=(bad, good))
        attempts = state["verification_receipt"]["attempts"]
        self.assertEqual(state["status"], "accepted")
        self.assertEqual(attempts[0]["failure"], {"phase": "gate", "check": "acceptance", "code": "exit_1",
                                                  "rollback_recorded": True, "next_action": "fallback",
                                                  "next_attempt": 2})
        self.assertNotIn("failure", attempts[1])

        self.folder = self.root / "budget-stop"
        state = self.run_job(routes=(bad, good), max_attempts=1)
        failure = state["verification_receipt"]["attempts"][0]["failure"]
        self.assertEqual((failure["next_action"], failure["rollback_recorded"]), ("stopped", True))
        self.assertNotIn("next_attempt", failure)

    def test_receipt_maps_worker_exit_only_for_builtin_entrypoint(self):
        adapter = Path(__file__).resolve().parents[1] / "commitverdict/controller/worker.py"
        exact = Route("local", (sys.executable, "-I", str(adapter), "/private/fixture.json"))
        spoof = Route("local", python("exit(30)"))
        for result, expected in (("exit_30", "invalid_response_json"), ("exit_31", "invalid_response_shape"),
                                 ("exit_32", "source_fragment_not_unique"), ("exit_33", "source_changed")):
            with self.subTest(result=result):
                attempt = {"executor": {"result": result, "native_diagnostic": {
                    "code": "provider_auth", "prompt_attempted": True}}, "checks": []}
                self.assertEqual(_receipt_failure(attempt, exact, self.policy.reviewer),
                                 {"phase": "executor", "code": expected})
                self.assertEqual(_receipt_failure(attempt, spoof, self.policy.reviewer),
                                 {"phase": "executor", "code": result})
        state = self.run_job(routes=(spoof,), max_attempts=1)
        failure = state["verification_receipt"]["attempts"][0]["failure"]
        self.assertEqual(failure, {"phase": "executor", "code": "exit_30", "rollback_recorded": True,
                                   "next_action": "stopped"})
        self.assertNotIn("/private", json.dumps(failure))

    def test_receipt_reports_review_failure_without_task_or_raw_logs(self):
        bad = Gate("independent", python("print('SENSITIVE'); exit(1)"))
        state = self.run_job(reviewer=bad)
        attempts = state["verification_receipt"]["attempts"]
        self.assertEqual(attempts[0]["failure"], {"phase": "review", "check": "independent", "code": "exit_1",
                                                  "rollback_recorded": True, "next_action": "retry",
                                                  "next_attempt": 2})
        self.assertEqual(attempts[1]["failure"]["next_action"], "stopped")
        self.assertNotIn("SENSITIVE", json.dumps(state["verification_receipt"]))

    def test_stops_after_two_identical_failed_checks(self):
        setting = Gate("reject", python("print('SENSITIVE'); exit(1)"))
        s = self.run_job(gates=(setting,), max_attempts=3)
        self.assertEqual((s["status"], s["reason"], s["attempt"]),
                         ("exhausted", "repeated_failure/gate/reject/exit_1", 2))
        attempts = s["verification_receipt"]["attempts"]
        expected = {"stage":"gate", "check":"reject", "result":"exit_1"}
        self.assertEqual([a["check_feedback"] for a in attempts], [expected, expected])
        self.assertNotIn("SENSITIVE", (self.folder / "state.json").read_text())
        self.assertFalse((self.folder / "attempt-2").exists())

    def test_only_structured_review_feedback_reaches_retry(self):
        reject = Gate("review", python("import os; from pathlib import Path;"
            """Path(os.environ['COMMITVERDICT_METRICS_FILE']).write_text('{"review_finding":"correctness","raw":"SENSITIVE"}');"""
            "exit(1)"))
        improve = Route("second", python("import json,os; from pathlib import Path;"
            "assert json.loads(os.environ['COMMITVERDICT_CHECK_FEEDBACK']) == "
            "{'stage':'review','check':'review','result':'exit_1','finding':'correctness'};"
            "assert Path('value').read_text() == '0'; Path('value').write_text('42')"))
        s = self.run_job(routes=(self.policy.routes[0], improve), reviewer=reject, max_attempts=3)
        self.assertEqual((s["status"], s["reason"], s["attempt"]),
                         ("exhausted", "repeated_failure/review/review/exit_1", 2))
        self.assertNotIn("SENSITIVE", (self.folder / "state.json").read_text())

    def test_each_gate_reads_a_clean_commit(self):
        mutate = Gate("mutate", python("from pathlib import Path; Path('value').unlink()"))
        s = self.run_job(gates=(mutate, self.policy.gates[0]))
        self.assertEqual(s["status"], "accepted")

    def test_hanging_worker_timeout_and_total_budget(self):
        hung = (Route("slow", python("import time; time.sleep(60)")),)
        s = self.run_job(routes=hung, step_seconds=.15, max_attempts=1)
        self.assertEqual(s["reason"], "attempt_budget/timeout")
        self.folder = self.root / "deadline"
        s = self.run_job(routes=hung, total_seconds=.8)
        self.assertEqual(s["reason"], "time_budget")

    def test_deadline_during_locked_worktree_creation(self):
        git = loop._git

        def interrupt(folder, cwd, *args, **kwargs):
            if args[:2] == ("worktree", "add"):
                # Reproduce Git's transient lock without relying on checkout speed.
                git(folder, cwd, "worktree", "add", "--lock", "--reason", "initializing", *args[2:])
                raise loop.BudgetExpired
            return git(folder, cwd, *args, **kwargs)

        with mock.patch.object(loop, "_git", interrupt):
            result = self.run_job()
        self.assertEqual((result["status"], result["reason"]), ("exhausted", "time_budget"))
        self.assertIsNone(result["commit"])
        self.assertEqual(result["allocated"], [])
        self.assertFalse((self.folder / "attempt-1").exists())
        self.assertNotIn(b"attempt-1", self.git("worktree", "list", "--porcelain", cwd=self.folder / "clone"))
        self.assertEqual(self.run_job(), result)

    def test_recovery_respects_unrelated_worktree_locks(self):
        self.folder = self.folder.resolve()
        clone = self.folder / "clone"
        self.folder.mkdir()
        self.git("clone", "-q", "--no-local", str(self.repo), str(clone))
        for name, reason in (("check-1-1", "initializing"), ("attempt-1", "operator hold")):
            self.git("worktree", "add", "--lock", "--reason", reason, "--detach",
                     str(self.folder / name), "HEAD", cwd=clone)
        with self.assertRaises(subprocess.CalledProcessError):
            loop._recover(self.folder, {"allocated": ["attempt-1"]})
        for name in ("attempt-1", "check-1-1"):
            self.assertTrue((self.folder / name / "value").is_file())

    def test_interrupted_controller_recovers_without_reusing_attempt(self):
        hung = Route("slow", python("import time; time.sleep(60)"))
        p = replace(self.policy, routes=(hung, self.policy.routes[0]), step_seconds=1.2)
        proc = self.start_in_background(p)
        for _ in range(200):
            # Allow the supervisor to become owner before interrupting its parent.
            if (self.folder / "attempt-1").is_dir():
                time.sleep(.15)
                break
            time.sleep(.02)
        proc.kill()
        proc.join(5)
        for _ in range(120):
            try:
                s = run(self.repo, self.folder, p)
                break
            except BlockingIOError:
                time.sleep(.05)
        else:
            self.fail("orphan retained lock after its deadline")
        self.assertEqual((s["status"], s["attempt"]), ("accepted", 2))
        self.assertTrue(any(e["stage"] == "recovered" for e in s["events"]))
        self.assertFalse(any((self.folder / "scratch").iterdir()))
        self.assertEqual(s["verification_receipt"]["attempts"][0]["executor"]["result"], "no_result")
        self.assertEqual(s["verification_receipt"]["metering_by_role"]["executor"]["dispatches"], 2)

    def test_cancel_and_concurrent_resume(self):
        p = replace(self.policy, routes=(Route("slow", python("import time; time.sleep(60)")),))
        proc = self.start_in_background(p)
        with self.assertRaises(BlockingIOError):
            run(self.repo, self.folder, p)
        cancel(self.folder)
        proc.join(5)
        self.assertEqual(proc.exitcode, 0)
        self.assertEqual(status(self.folder)["status"], "cancelled")
        self.assertFalse((self.folder / "attempt-1").exists())

    def test_worker_artifacts_and_home_are_excluded(self):
        (self.repo / ".gitignore").write_text("scratch\n")
        self.git("add", ".gitignore")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "ignore scratch")
        worker = python("from pathlib import Path; Path('value').write_text('42');"
                        "Path('scratch').touch(); (Path.home()/'marker').touch()")
        clean = Gate("clean", python("from pathlib import Path; assert not Path('scratch').exists();"
                                    "assert not (Path.home()/'marker').exists()"))
        s = self.run_job(routes=(Route("worker", worker),), gates=(clean,))
        self.assertEqual(s["status"], "accepted")
        self.assertFalse((Path(s["worktree"]) / "scratch").exists())

    def test_metering_requires_complete_coverage(self):
        usage = {"tokens": {"input": 2, "output": 3, "total": 5}, "cost": .25}
        report = f"import os; from pathlib import Path; Path(os.environ['COMMITVERDICT_METRICS_FILE']).write_text({json.dumps(usage)!r})"
        worker = Route("writer", python(report + "; Path('value').write_text('42')"))
        s = self.run_job(routes=(worker,), reviewer=Gate("metered", python(report)))
        self.assertEqual(s["usage"], {"input": 4, "output": 6, "total": 10})
        self.assertEqual(s["cost"], .5)
        self.folder = self.root / "partial"
        s = self.run_job(routes=(worker,))
        self.assertIsNone(s["usage"])
        self.assertIsNone(s["cost"])
        self.assertEqual(s["metering"]["cost_reports"], 1)
        self.assertEqual(s["metering"]["observed_cost"], .25)

    def test_metering_by_role_requires_per_role_coverage(self):
        events = [
            {"stage": "executor"},
            {"stage": "executor_result", "metrics": {"tokens": {"input": 3, "total": 3, "reasoning": 9}, "cost": .5,
                                                     "route": {"provider": "p", "model": "m"}}},
            {"stage": "gate"}, {"stage": "gate_result", "metrics": {"tokens": {"input": 100}, "cost": 9}},
            {"stage": "review"},
            {"stage": "review_result", "metrics": {"tokens": {"input": 1}, "cost": 0, "review_finding": "none"}},
            {"stage": "rollback", "reason": "review/review/exit_1"},
            {"stage": "executor"},
            {"stage": "executor_result", "metrics": {"tokens": {"input": 4, "output": 1}, "cost": .25}},
            {"stage": "review"},  # Interrupted: started without a persisted result.
        ]
        zero = dict.fromkeys(("input", "output", "cacheRead", "cacheWrite", "total"), 0)
        self.assertEqual(_metering_by_role(events), {
            "executor": {"dispatches": 2, "cost_reports": 2, "cost": .75, "usage": {"input": 7},
                         "token_reports": {**zero, "input": 2, "output": 1, "total": 1}},
            "review": {"dispatches": 2, "cost_reports": 1, "cost": None, "usage": None,
                       "token_reports": {**zero, "input": 1}},
        })
        empty = {"dispatches": 0, "cost_reports": 0, "cost": None, "usage": None, "token_reports": zero}
        self.assertEqual(_metering_by_role([{"stage": "queued"}]), {"executor": empty, "review": empty})

    def test_receipt_reports_metering_by_role(self):
        def report(usage):
            return ("import os; from pathlib import Path;"
                    f"Path(os.environ['COMMITVERDICT_METRICS_FILE']).write_text({json.dumps(usage)!r});")
        worker = Route("writer", python(report({"tokens": {"input": 2, "output": 0, "total": 2}, "cost": 0})
                                        + "Path('value').write_text('42')"))
        reviewer = Gate("metered", python(report({"tokens": {"input": 5, "cacheRead": 1}, "raw": "SENSITIVE"})))
        s = self.run_job(routes=(worker,), reviewer=reviewer)
        self.assertEqual(s["status"], "accepted")
        self.assertEqual((s["usage"], s["cost"]), ({"input": 7}, None))
        receipt = s["verification_receipt"]
        self.assertEqual([c["result"] for c in receipt["attempts"][0]["checks"]], ["pass", "pass"])
        zero = dict.fromkeys(("input", "output", "cacheRead", "cacheWrite", "total"), 0)
        self.assertEqual(receipt["metering_by_role"], {
            "executor": {"dispatches": 1, "cost_reports": 1, "cost": 0,
                         "usage": {"input": 2, "output": 0, "total": 2},
                         "token_reports": {**zero, "input": 1, "output": 1, "total": 1}},
            "review": {"dispatches": 1, "cost_reports": 0, "cost": None, "usage": {"input": 5, "cacheRead": 1},
                       "token_reports": {**zero, "input": 1, "cacheRead": 1}},
        })
        self.assertEqual(receipt["unmetered_roles"], ["hermes", "background"])
        self.assertNotIn("SENSITIVE", (self.folder / "state.json").read_text())

    def test_invalid_metrics_are_unknown(self):
        for name, snippet in (
            ("link", "p.symlink_to('/dev/null')"),
            ("nan", """p.write_text('{"tokens":{"input":true,"total":-2},"cost":NaN}')"""),
            ("type", "p.write_text('[]')"),
        ):
            with self.subTest(name=name):
                self.folder = self.root / name
                reviewer = Gate(name, python("import os; from pathlib import Path;"
                    "p=Path(os.environ['COMMITVERDICT_METRICS_FILE']);" + snippet))
                s = self.run_job(reviewer=reviewer)
                self.assertEqual(s["status"], "accepted")
                self.assertEqual(s["metering"]["observed_tokens"], {})
                self.assertIsNone(s["metering"]["observed_cost"])

    @unittest.skipUnless(shutil.which("go"), "Go SDK required for language integration")
    def test_go_build_unit_and_integration(self):
        go = shutil.which("go")
        (self.repo / "go.mod").write_text("module example.invalid/calc\n\ngo 1.22\n")
        (self.repo / "calc.go").write_text("package calc\nfunc Add(a,b int) int { return a-b }\n")
        (self.repo / "calc_test.go").write_text(
            'package calc\nimport "testing"\n'
            'func TestAdd(t *testing.T){ if Add(1,2)!=3 {t.Fatal("sum")} }\n'
            'func TestComposition(t *testing.T){ if Add(Add(1,2),3)!=6 {t.Fatal("composition")} }\n')
        cli = self.repo / "cmd" / "sum"
        cli.mkdir(parents=True)
        (cli / "main.go").write_text('package main\nimport ("fmt"; "example.invalid/calc")\n'
                                     'func main(){fmt.Println(calc.Add(40, 2))}\n')
        self.git("add", "go.mod", "calc.go", "calc_test.go", "cmd/sum/main.go")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "go fixture")
        worker = python("from pathlib import Path; p=Path('calc.go'); "
                        "p.write_text(p.read_text().replace('a-b','a+b'))")
        integration = python(f"import subprocess; assert subprocess.check_output([{go!r}, 'run', './cmd/sum']) == b'42\\n'")
        gates = (Gate("build", (go, "build", "./...")), Gate("tests", (go, "test", "./...")),
                 Gate("cli_integration", integration))
        review = Gate("review", python("from pathlib import Path; "
                                      "assert 'return a+b' in Path('calc.go').read_text()"))
        s = self.run_job(routes=(Route("scripted", worker),), allowed_paths=("calc.go",),
                         gates=gates, reviewer=review, total_seconds=120, step_seconds=90)
        self.assertEqual((s["status"], s["attempt"]), ("accepted", 1), s["reason"])

    def test_external_cancel_before_start(self):
        marker = self.root / "cancel"
        marker.touch()
        s = run(self.repo, self.folder, self.policy, cancel_file=marker)
        self.assertEqual((s["status"], s["attempt"]), ("cancelled", 0))
        self.assertFalse((self.folder / "clone").exists())

    def test_cost_limit_blocks_next_dispatch(self):
        worker = Route("writer", python("import os; from pathlib import Path;"
            "Path('value').write_text('42');"
            """Path(os.environ['COMMITVERDICT_METRICS_FILE']).write_text('{"cost":0.5}')"""))
        s = self.run_job(routes=(worker,), max_cost_usd=.5)
        self.assertEqual((s["status"], s["reason"]), ("exhausted", "cost_budget"))
        self.assertEqual(s["metering"]["dispatches"], 1)
        self.assertFalse((self.folder / "attempt-1").exists())

    def test_cost_limit_requires_complete_price_reports(self):
        s = self.run_job(max_cost_usd=10)
        self.assertEqual((s["status"], s["reason"]), ("exhausted", "cost_unknown"))
        self.assertEqual(s["metering"]["dispatches"], 1)
        self.assertIsNone(s["cost"])

    def test_token_admission_uses_persisted_role_reports(self):
        def admit(role, limits, *events):
            try:
                _admit_tokens({"events": list(events)}, limits, role)
            except CostStop as stop:
                return str(stop)
            return "admitted"

        def done(role, tokens):
            return {"stage": role}, {"stage": role + "_result", "metrics": {"tokens": tokens}}

        self.assertEqual(admit("executor", {}, {"stage": "executor"}), "admitted")
        self.assertEqual(admit("executor", {"executor": 1}), "admitted")
        self.assertEqual(admit("executor", {"executor": 0}), "token_budget/executor")
        self.assertEqual(admit("executor", {"executor": 1}, *done("executor", {"total": 0})), "admitted")
        self.assertEqual(admit("executor", {"executor": 9}, *done("executor", {"total": 4}),
                               *done("executor", {"total": 5})), "token_budget/executor")
        self.assertEqual(admit("executor", {"executor": 9}, *done("executor", {"input": 1, "output": 1})),
                         "token_unknown/executor")
        # Interrupted: a start without a persisted result.
        self.assertEqual(admit("executor", {"executor": 9}, *done("executor", {"total": 1}), {"stage": "executor"}),
                         "token_unknown/executor")
        # Another role's unknown or exhausted spend never affects this role.
        self.assertEqual(admit("review", {"executor": 1, "review": 5}, {"stage": "executor"},
                               *done("executor", {"total": 50}), *done("review", {"total": 4})), "admitted")
        self.assertEqual(admit("executor", {"executor": 5, "review": 0}, *done("executor", {"total": 1}),
                               {"stage": "review"}), "admitted")

    def test_missing_executor_report_allows_review_but_blocks_next_executor(self):
        reject = Gate("review", reporting("exit(9)", {"tokens": {"total": 5}}))
        limits = {"executor": 100, "review": 100}
        s = self.run_job(reviewer=reject, max_tokens_by_role=limits)
        self.assertEqual((s["status"], s["reason"], s["attempt"]), ("exhausted", "token_unknown/executor", 1))
        receipt = s["verification_receipt"]
        by_role = receipt["metering_by_role"]
        self.assertEqual((by_role["executor"]["dispatches"], by_role["review"]["dispatches"]), (1, 1))
        self.assertEqual(by_role["review"]["usage"], {"total": 5})
        self.assertEqual([c["result"] for c in receipt["attempts"][0]["checks"]], ["pass", "exit_9"])
        self.assertEqual(receipt["max_tokens_by_role"], limits)
        self.assertFalse((self.folder / "attempt-1").exists())

    def test_token_limit_blocks_next_same_role_dispatch_at_limit(self):
        reject = Gate("review", python("exit(9)"))
        for total, limit, reason, dispatches in ((5, 5, "token_budget/executor", 1),
                                                 (5, 6, "attempt_budget/review/review/exit_9", 2),
                                                 (0, 1, "attempt_budget/review/review/exit_9", 2)):
            with self.subTest(total=total, limit=limit):
                self.folder = self.root / f"limit-{total}-{limit}"
                worker = Route("writer", reporting("Path('value').write_text('42')",
                                                   {"tokens": {"input": 9, "total": total}}))
                s = self.run_job(routes=(worker,), reviewer=reject, max_tokens_by_role={"executor": limit})
                self.assertEqual((s["status"], s["reason"]), ("exhausted", reason))
                self.assertEqual(s["verification_receipt"]["metering_by_role"]["executor"]["dispatches"], dispatches)

    def test_token_limit_requires_explicit_total(self):
        worker = Route("writer", reporting("Path('value').write_text('42')", {"tokens": {"input": 3, "output": 2}}))
        s = self.run_job(routes=(worker,), reviewer=Gate("review", python("exit(9)")),
                         max_tokens_by_role={"executor": 100})
        self.assertEqual((s["status"], s["reason"]), ("exhausted", "token_unknown/executor"))
        executor = s["verification_receipt"]["metering_by_role"]["executor"]
        self.assertEqual((executor["dispatches"], executor["usage"]), (1, {"input": 3, "output": 2}))

    def test_zero_review_limit_prevents_reviewer_launch_and_acceptance(self):
        marker = self.root / "reviewed"
        reviewer = Gate("review", python(f"from pathlib import Path; Path({str(marker)!r}).touch()"))
        s = self.run_job(reviewer=reviewer, max_tokens_by_role={"review": 0})
        self.assertEqual((s["status"], s["reason"], s["commit"], s["worktree"]),
                         ("exhausted", "token_budget/review", None, None))
        self.assertFalse(marker.exists())
        receipt = s["verification_receipt"]
        self.assertIsNone(receipt["accepted_sha"])
        self.assertIsNotNone(receipt["attempts"][0]["candidate_sha"])
        self.assertEqual([c["result"] for c in receipt["attempts"][0]["checks"]], ["pass", "not_run"])
        self.assertEqual(receipt["metering_by_role"]["review"]["dispatches"], 0)
        self.assertEqual(receipt["max_tokens_by_role"], {"review": 0})
        self.assertFalse(any((self.folder / name).exists() for name in ("attempt-1", "check-1-1", "accepted-1")))

    def test_rejects_invalid_token_limits(self):
        for limits in ({"executor": True}, {"executor": 1.0}, {"planner": 1}, {"executor": -1},
                       {"review": 2**63}, {1: 1}, ["executor"], None):
            with self.subTest(limits=repr(limits)):
                with self.assertRaisesRegex(ValueError, "invalid token budget"):
                    self.run_job(max_tokens_by_role=limits)
                self.assertFalse(self.folder.exists())

    def test_token_limits_bind_fingerprint_and_keep_legacy_runs(self):
        legacy = self.run_job()
        self.assertNotIn("max_tokens_by_role", legacy["verification_receipt"])
        self.assertEqual(self.run_job(max_tokens_by_role={}), legacy)
        with self.assertRaisesRegex(ValueError, "original"):
            self.run_job(max_tokens_by_role={"executor": 10})

        self.folder = self.root / "limited"
        limits = {"review": 10**6, "executor": 10**6}
        s = self.run_job(max_tokens_by_role=limits)
        # Only the next dispatch is gated: the unreported executor result does not invalidate acceptance.
        self.assertEqual(s["status"], "accepted")
        settings = asdict(replace(self.policy, max_tokens_by_role=limits))
        for key in ("max_cost_usd", "conditional_gates", "isolation", "runtimes", "native_proposal_only",
                    "shared_hermes_budget", "docker_verifier", "verification", "external"):
            settings.pop(key)
        self.assertEqual(s["policy"], hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest())
        self.assertNotEqual(s["policy"], legacy["policy"])
        self.assertEqual(s["verification_receipt"]["max_tokens_by_role"], limits)
        for changed in ({}, {"executor": 10**6}, {"executor": 10**6, "review": 10**6 - 1}):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "original"):
                self.run_job(max_tokens_by_role=changed)
        self.assertEqual(self.run_job(max_tokens_by_role=dict(reversed(limits.items()))), s)

    def test_rejects_config_drift(self):
        self.run_job()
        with self.assertRaisesRegex(ValueError, "original"):
            self.run_job(max_attempts=100)

    def test_legacy_profile_fingerprint_and_receipt_are_unchanged(self):
        s = self.run_job()
        settings = asdict(self.policy)
        for key in ("max_cost_usd", "conditional_gates", "isolation", "runtimes", "native_proposal_only",
                    "max_tokens_by_role", "shared_hermes_budget", "docker_verifier", "verification", "external"):
            settings.pop(key)
        self.assertEqual(s["policy"], hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest())
        self.assertNotIn("max_tokens_by_role", s["verification_receipt"])
        self.assertNotIn("isolation", s["verification_receipt"])
        self.assertNotIn("native_proposal_only", s["verification_receipt"])
        self.assertNotIn("shared_hermes_token_limit", s["verification_receipt"])
        self.assertNotIn("verifier_image_id", s["verification_receipt"])

    def test_isolation_fails_closed_without_dispatch(self):
        marker = self.root / "dispatched"
        touch = Gate("touch", python(f"from pathlib import Path; Path({str(marker)!r}).touch()"))
        for name, launcher in (("missing", str(self.root / "no-bwrap")), ("unusable", "/usr/bin/false")):
            with self.subTest(name=name):
                self.folder = self.root / name
                with mock.patch.object(isolation, "BWRAP_PATHS", (launcher,)):
                    s = self.run_job(routes=(Route("touch", touch.argv),), gates=(touch,), reviewer=touch,
                                     isolation="bwrap")
                self.assertEqual(s["status"], "failed")
                self.assertRegex(s["reason"],
                    r"^isolation_unavailable/(sandbox_missing|sandbox_unusable|unsupported_platform)$")
                self.assertEqual((s["attempt"], s["metering"]["dispatches"]), (0, 0))
                self.assertFalse(any(e["stage"] in ("executor", "gate", "review") for e in s["events"]))
                self.assertFalse(marker.exists())
                self.assertFalse((self.folder / "clone").exists())
                self.assertEqual(s["verification_receipt"]["isolation"], "bwrap")

    def test_isolation_mode_is_bound_to_the_persisted_policy(self):
        self.run_job()
        with self.assertRaisesRegex(ValueError, "original"):
            self.run_job(isolation="bwrap")
        self.folder = self.root / "isolated"
        with mock.patch.object(isolation, "BWRAP_PATHS", ()):
            self.run_job(isolation="bwrap")
        with self.assertRaisesRegex(ValueError, "original"):
            self.run_job()

    def test_rejects_unsafe_isolation_settings(self):
        cases = [{"isolation": "chroot"}, {"runtimes": ("/opt/python",)}]
        cases += [{"isolation": "bwrap", "runtimes": (path,)} for path in (
            "/", "/opt", "/home/user/python", "/tmp/python", "/root/python", "opt/python", "/opt/../home/x")]
        for changes in cases:
            with self.subTest(**{k: str(v) for k, v in changes.items()}):
                with self.assertRaises(ValueError):
                    self.run_job(**changes)
                self.assertFalse(self.folder.exists())

    def test_sandbox_refuses_mounts_exposing_home_or_controller_state(self):
        runtime = self.root / "runtime"
        runtime.mkdir()
        (self.root / "link").symlink_to(self.repo)
        home = self.root / "home"
        home.mkdir()
        roots = (self.repo, self.folder)
        with mock.patch.object(isolation, "_PRIVATE", ()), mock.patch.dict(os.environ, {"HOME": str(home)}):
            self.assertEqual(isolation.mounts((str(runtime),), roots), (os.path.realpath(runtime),))
            for name, path in (("contains", self.root), ("symlink", self.root / "link"),
                               ("inside", self.repo), ("home", home)):
                with self.subTest(configured=name), self.assertRaisesRegex(ValueError, "must not expose"):
                    isolation.mounts((str(path),), roots)
            with mock.patch.object(isolation, "_SYSTEM", (str(self.root),)):
                with self.subTest(built_in="system"), self.assertRaisesRegex(ValueError, "must not expose"):
                    isolation.mounts((), roots)
        with self.assertRaisesRegex(ValueError, "approved"):
            isolation.mounts((str(runtime),), roots)

    def test_sandbox_command_mounts_only_the_step(self):
        tree, step = self.root / "tree", self.root / "step"
        tree.mkdir()
        (tree / ".git").write_text("gitdir: /hidden\n")
        argv = isolation.command("/usr/bin/bwrap", ("/opt/python",), ("/opt/python/bin/python3", "-I"), tree, step)
        self.assertEqual(argv[-2:], ["/opt/python/bin/python3", "-I"])
        options = argv[1:-2]
        for flag in ("--unshare-all", "--die-with-parent", "--new-session"):
            self.assertIn(flag, options)
        binds = [tuple(options[i:i + 3]) for i, arg in enumerate(options)
                 if arg in ("--bind", "--ro-bind", "--ro-bind-try")]
        self.assertEqual([b[1:] for b in binds if b[0] == "--bind"], [(str(tree), "/work"), (str(step), "/step")])
        self.assertIn(("--ro-bind", str(tree / ".git"), "/work/.git"), binds)
        self.assertIn(("--ro-bind", "/opt/python", "/opt/python"), binds)
        for broad in ("/", "/usr", "/usr/local", "/home", "/tmp", "/run", "/etc"):
            self.assertNotIn(broad, [b[1] for b in binds])

    def test_server_binds_isolation_and_excludes_native_jobs(self):
        from commitverdict import server
        control = self.root / "control"
        (control / "jobs").mkdir(parents=True)
        command = lambda name, argv: {"name": name, "argv": list(argv)}
        job = {"repo": str(self.repo), "routes": [command("local", WRITE)], "gates": [command("acceptance", CHECK)],
               "reviewer": command("review", CHECK), "allowed_paths": ["value"], "max_attempts": 1,
               "step_seconds": 3, "total_seconds": 30, "isolation": "bwrap", "runtimes": ["/opt/python"]}
        parsed = server.policy(job)
        self.assertEqual((parsed.isolation, parsed.runtimes), ("bwrap", ("/opt/python",)))
        self.assertEqual(server.policy({**job, "isolation": "none", "runtimes": []}).isolation, "none")
        with self.assertRaisesRegex(ValueError, "invalid isolation configuration"):
            server.policy({**job, "runtimes": "/opt/python"})
        (control / "jobs" / "iso.json").write_text(json.dumps(
            {**job, "native_baseline_task": "Change value", "allow_native_engineering": True}))
        with self.assertRaisesRegex(ValueError, "isolation_excludes_native_engineering"):
            server.start_job(control, {"job": "iso"})
        self.assertFalse((control / "runs").exists())


def _processes(token):
    # Only the spawned descendant carries the token as a whole argument; its parent embeds it in source.
    found = []
    for entry in Path("/proc").iterdir():
        try:
            if entry.name.isdigit() and token.encode() in (entry / "cmdline").read_bytes().split(b"\0"):
                found.append(entry.name)
        except OSError:
            continue
    return found


class BubblewrapTests(unittest.TestCase):
    """Real Linux confinement. CI sets COMMITVERDICT_REQUIRE_BWRAP=1 so this class cannot silently skip."""

    git = LoopTests.git
    run_job = LoopTests.run_job

    def setUp(self):
        try:
            isolation.locate("bwrap")
            runtime = os.path.realpath(sys.base_prefix)
            runtimes = () if runtime == "/usr" or runtime.startswith("/usr/") else (runtime,)
            isolation.check_mode("bwrap", runtimes)
        except (isolation.Unavailable, ValueError) as exc:
            if os.environ.get("COMMITVERDICT_REQUIRE_BWRAP") == "1":
                self.fail(f"required Bubblewrap check cannot run: {exc}")
            self.skipTest(f"Bubblewrap unavailable: {exc}")
        LoopTests.setUp(self)
        self.exe = os.path.realpath(sys.executable)
        check = Gate("acceptance", self.python("from pathlib import Path; assert Path('value').read_text() == '42';"
                                               "(Path.home() / 'scratch').write_text('ok')"))
        self.policy = replace(self.policy, routes=(Route("local", self.python("from pathlib import Path;"
                              "Path('value').write_text('42')")),), gates=(check,), reviewer=check,
                              isolation="bwrap", runtimes=runtimes, step_seconds=20, total_seconds=90)

    def python(self, source):
        return (self.exe, "-I", "-c", source)

    def test_external_ci_gate_checks_and_audits_the_same_sha(self):
        root = Path(__file__).resolve().parents[1]
        launcher = self.root / "commitverdict"
        launcher.write_text('#!/bin/sh\nexec "$COMMITVERDICT_PYTHON" -m commitverdict "$@"\n')
        launcher.chmod(0o700)
        profile = self.root / "profile.json"
        profile.write_text(json.dumps({
            "allowed_paths": ["value"], "isolation": "bwrap", "runtimes": self.policy.runtimes,
            "gates": [asdict(self.policy.gates[0])],
            "reviewer": {"name": "review", "argv": self.python("import os; assert os.getcwd() == '/work'")},
            "verification": {"spec": {"goal": "Set value", "criteria": ["Must be 42"]},
                             "invariants": [{"id": "VALUE", "check": "acceptance", "criterion": 1}]},
        }))
        base = self.git("rev-parse", "HEAD").decode()
        for value, expected in [("41", 1), ("42", 0)]:
            (self.repo / "value").write_text(value)
            self.git("-c", "user.name=fixture", "-c", "user.email=fixture@localhost", "commit", "-qam", value)
            head = self.git("rev-parse", "HEAD").decode()
            env = dict(os.environ, COMMITVERDICT_PYTHON=sys.executable, COMMITVERDICT_BIN=str(launcher), BASE_SHA=base,
                       HEAD_SHA=head, PRIVATE_DIR=str(self.root), CHECKOUT=str(self.repo), OPERATOR_PROFILE=str(profile))
            result = subprocess.run(["sh", "integrations/ci/verify.sh"], cwd=root, env=env,
                                    text=True, capture_output=True, timeout=90)
            self.assertEqual(result.returncode, expected, result.stderr)
            if expected == 0:
                self.assertEqual(json.loads(result.stdout)["accepted_sha"], head)
            self.assertEqual(self.git("rev-parse", "HEAD").decode(), head)

    def test_steps_see_only_their_worktree(self):
        secret = self.root / "secret"
        secret.write_text("SENSITIVE")
        escape = self.root / "escape"
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]
        unrelated = [str(secret), str(self.folder / "state.json"), str(self.repo / "value"),
                     str(Path(__file__).resolve())]
        probe = self.python(f"""
import os, socket
from pathlib import Path
def denied(action):
    try:
        action()
    except OSError:
        return True
    return False
assert Path.cwd() == Path('/work') and Path('value').read_text() == '0'
assert os.environ['HOME'] == '/step/home' and 'COMMITVERDICT_LEAK' not in os.environ
assert os.getpid() < 10
for target in {unrelated!r}:
    assert denied(lambda: open(target).read()), target
assert denied(lambda: open({str(escape)!r}, 'w').write('x'))
assert denied(lambda: os.listdir({str(Path.home())!r}))
assert denied(lambda: open('.git', 'a').write('x'))
assert denied(lambda: socket.create_connection(('127.0.0.1', {port}), timeout=2))
Path('value').write_text('42')
""")
        with mock.patch.dict(os.environ, {"COMMITVERDICT_LEAK": "1"}):
            s = self.run_job(routes=(Route("probe", probe),), max_attempts=1)
        self.assertEqual((s["status"], s["reason"]), ("accepted", "checks_passed"))
        self.assertEqual(self.git("show", s["commit"] + ":value", cwd=s["worktree"]), b"42")
        self.assertEqual((self.repo / "value").read_text(), "0")
        self.assertEqual(secret.read_text(), "SENSITIVE")
        self.assertEqual(s["verification_receipt"]["isolation"], "bwrap")
        self.assertFalse(escape.exists())
        listener.setblocking(False)
        with self.assertRaises(BlockingIOError):
            listener.accept()

    def test_timeout_kills_every_sandboxed_process(self):
        token = uuid.uuid4().hex
        hung = self.python("import subprocess, sys, time;"
                           f"subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', {token!r}],"
                           "start_new_session=True); time.sleep(60)")
        outcome = {}
        worker = threading.Thread(target=lambda: outcome.update(
            self.run_job(routes=(Route("hung", hung),), step_seconds=4, max_attempts=1)))
        worker.start()
        deadline = time.monotonic() + 10
        while not _processes(token):
            self.assertLess(time.monotonic(), deadline, "sandboxed descendant never started")
            time.sleep(.02)
        worker.join(30)
        self.assertEqual(outcome["reason"], "attempt_budget/timeout")
        deadline = time.monotonic() + 5
        while _processes(token):
            self.assertLess(time.monotonic(), deadline, "sandboxed descendant survived the step")
            time.sleep(.02)
        self.assertFalse(any((self.folder / "scratch").iterdir()))


if __name__ == "__main__":
    unittest.main()
