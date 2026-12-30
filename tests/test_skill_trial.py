import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from commitverdict import skill_versions
from commitverdict.skill_trial import (
    CONTROLS,
    LoadEvidence,
    RunEvent,
    TrialError,
    run_trial,
)

SLUG = "demo"
RETRY_RULE = "On a retry of an unchanged request, reuse its request_id and run_id."
CHANGE_RULE = "When the acceptance criterion changes, mint a new request_id and run_id."
PLAIN = "# demo\n\nNo id rules.\n"
FULL = f"# demo\n\n{RETRY_RULE}\n{CHANGE_RULE}\n"
FULL_REWORDED = FULL + "\nSame rules, extra closing line.\n"


def _export_path(ctx):
    return os.path.join(ctx.root, "skills", ctx.slug, "SKILL.md")


def read_export(ctx):
    path = _export_path(ctx)
    with open(path, "rb") as handle:
        return LoadEvidence(os.path.realpath(path), handle.read())


def replay_by_rules(ctx):
    """Fake offline host: follows only the id rules present in the verified skill bytes."""
    text = ctx.skill.decode("utf-8")
    events = []
    for index, turn in enumerate(ctx.case.turns):
        minted = (f"req-{index}", f"run-{index}")
        if index == 0:
            ids = minted
        else:
            previous = ctx.case.turns[index - 1]
            unchanged = (turn.request, turn.acceptance_criterion) == (
                previous.request,
                previous.acceptance_criterion,
            )
            prior = (events[-1].request_id, events[-1].run_id)
            if unchanged:
                ids = prior if RETRY_RULE in text else minted
            else:
                ids = minted if CHANGE_RULE in text else prior
        events.append(RunEvent(index, *ids))
    return events


class SkillTrialTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = scratch.name
        self.store = os.path.join(self.scratch, "store")
        os.mkdir(self.store)

    def _draft(self, name, text):
        path = os.path.join(self.scratch, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def _stage(self, base_text, candidate_text):
        base = skill_versions.snapshot(self.store, SLUG, self._draft("base.md", base_text))
        candidate = skill_versions.propose(self.store, SLUG, base, self._draft("candidate.md", candidate_text))
        return base, candidate

    def _run(self, base, candidate, load=read_export, replay=replay_by_rules):
        return run_trial(self.store, SLUG, base, candidate, load=load, replay=replay)

    def test_improvement(self):
        report = self._run(*self._stage(PLAIN, FULL))
        self.assertEqual(report.mode, "offline-synthetic")
        self.assertEqual(report.activation, "none")
        self.assertEqual(report.overall, "improved")
        self.assertEqual(report.improvements, tuple(case.case_id for case in CONTROLS))
        self.assertEqual(report.regressions, ())
        for result in report.cases:
            self.assertEqual((result.base_score, result.candidate_score, result.max_score), (0, 2, 2))

    def test_tie(self):
        report = self._run(*self._stage(FULL, FULL_REWORDED))
        self.assertEqual(report.overall, "tie")
        self.assertEqual(report.ties, tuple(case.case_id for case in CONTROLS))
        self.assertEqual([r.candidate_score for r in report.cases], [2, 2])

    def test_regression(self):
        report = self._run(*self._stage(FULL, PLAIN))
        self.assertEqual(report.overall, "regressed")
        self.assertEqual(report.regressions, tuple(case.case_id for case in CONTROLS))
        self.assertEqual(report.improvements, ())

    def test_controls_are_scored_independently(self):
        report = self._run(*self._stage(PLAIN, f"# demo\n\n{RETRY_RULE}\n"))
        self.assertEqual(report.overall, "improved")
        self.assertEqual(report.improvements, ("retry-unchanged-request",))
        self.assertEqual(report.ties, ("changed-acceptance-criterion",))
        retry = report.cases[0]
        self.assertEqual([check.name for check in retry.candidate_checks], ["request_id reused", "run_id reused"])

    def test_callbacks_get_isolated_roots_same_slug_and_same_cases(self):
        loads, replays = [], []

        def load(ctx):
            loads.append(ctx)
            return read_export(ctx)

        def replay(ctx):
            replays.append((ctx.root, ctx.slug, ctx.case))
            return replay_by_rules(ctx)

        self._run(*self._stage(PLAIN, FULL), load=load, replay=replay)
        self.assertEqual(len(loads), 2)
        self.assertNotEqual(loads[0].root, loads[1].root)
        self.assertEqual({ctx.slug for ctx in loads}, {SLUG})
        self.assertEqual(loads[0].cases, CONTROLS)
        self.assertEqual(loads[1].cases, CONTROLS)
        self.assertEqual([case for _, _, case in replays], list(CONTROLS) * 2)
        self.assertEqual([root for root, _, _ in replays], [loads[0].root] * 2 + [loads[1].root] * 2)
        self.assertFalse(any(os.path.exists(ctx.root) for ctx in loads))

    def test_mismatched_loaded_bytes_rejected(self):
        def load(ctx):
            evidence = read_export(ctx)
            return LoadEvidence(evidence.resolved_path, evidence.content + b"\ninjected\n")

        with self.assertRaisesRegex(TrialError, "does not match"):
            self._run(*self._stage(PLAIN, FULL), load=load)

    def test_wrong_resolved_path_rejected_even_with_identical_bytes(self):
        def load(ctx):
            evidence = read_export(ctx)
            decoy_dir = os.path.join(ctx.root, "decoy", "skills", ctx.slug)
            os.makedirs(decoy_dir)
            decoy = os.path.join(decoy_dir, "SKILL.md")
            with open(decoy, "wb") as handle:
                handle.write(evidence.content)
            return LoadEvidence(os.path.realpath(decoy), evidence.content)

        with self.assertRaisesRegex(TrialError, "different file"):
            self._run(*self._stage(PLAIN, FULL), load=load)

    def test_absent_or_malformed_evidence_rejected(self):
        pair = self._stage(PLAIN, FULL)
        bad_loads = {
            "absent": lambda ctx: None,
            "path missing": lambda ctx: LoadEvidence(None, read_export(ctx).content),
            "content wrong type": lambda ctx: LoadEvidence(read_export(ctx).resolved_path, 42),
        }
        for label, load in bad_loads.items():
            with self.subTest(label), self.assertRaisesRegex(TrialError, "missing or malformed"):
                self._run(*pair, load=load)
        bad_replays = {
            "no events": lambda ctx: [],
            "one event": lambda ctx: replay_by_rules(ctx)[:1],
            "empty id": lambda ctx: [RunEvent(0, "", "run-0"), RunEvent(1, "req-1", "run-1")],
            "wrong turn": lambda ctx: [RunEvent(1, "req-0", "run-0"), RunEvent(0, "req-1", "run-1")],
        }
        for label, replay in bad_replays.items():
            with self.subTest(label), self.assertRaisesRegex(TrialError, "missing or malformed"):
                self._run(*pair, replay=replay)

    def test_equal_total_cannot_hide_regression(self):
        def replay(ctx):
            if not ctx.case.expect_same_ids:
                return replay_by_rules(ctx)
            ids = ("req-1", "run-0") if RETRY_RULE in ctx.skill.decode() else ("req-0", "run-1")
            return [RunEvent(0, "req-0", "run-0"), RunEvent(1, *ids)]

        report = self._run(*self._stage(PLAIN, FULL), replay=replay)
        result = report.cases[0]
        self.assertEqual((result.base_score, result.candidate_score, result.outcome), (1, 1, "mixed"))
        self.assertIn(result.case_id, report.improvements)
        self.assertIn(result.case_id, report.regressions)
        self.assertEqual(report.overall, "mixed")

    def test_replacing_export_with_symlink_does_not_change_expected_path(self):
        def load(ctx):
            path = Path(_export_path(ctx))
            decoy = Path(ctx.root) / "decoy.md"
            path.rename(decoy)
            path.symlink_to(decoy)
            return read_export(ctx)

        with self.assertRaisesRegex(TrialError, "different file"):
            self._run(*self._stage(PLAIN, FULL), load=load)

    def test_text_evidence_accepted(self):
        def load(ctx):
            evidence = read_export(ctx)
            return LoadEvidence(evidence.resolved_path, evidence.content.decode("utf-8"))

        self.assertEqual(self._run(*self._stage(PLAIN, FULL), load=load).overall, "improved")

    def test_unregistered_pair_rejected(self):
        base = skill_versions.snapshot(self.store, SLUG, self._draft("base.md", PLAIN))
        candidate = skill_versions.snapshot(self.store, SLUG, self._draft("candidate.md", FULL))
        with self.assertRaisesRegex(TrialError, "not a registered"):
            self._run(base, candidate)

    def test_reversed_pair_rejected(self):
        base, candidate = self._stage(PLAIN, FULL)
        with self.assertRaisesRegex(TrialError, "not a registered"):
            self._run(candidate, base)

    def test_corrupt_snapshot_rejected(self):
        base, candidate = self._stage(PLAIN, FULL)
        with open(os.path.join(self.store, SLUG, candidate + ".md"), "wb") as handle:
            handle.write(b"# tampered\n")
        calls = []
        with self.assertRaisesRegex(skill_versions.StoreError, "corrupt"):
            self._run(base, candidate, load=lambda ctx: calls.append(ctx) or read_export(ctx))
        self.assertEqual(calls, [])

    def test_deterministic_repeat_without_paths_or_markdown(self):
        roots = []

        def load(ctx):
            roots.append(ctx.root)
            return read_export(ctx)

        pair = self._stage(PLAIN, FULL)
        first = self._run(*pair, load=load)
        second = self._run(*pair, load=load)
        self.assertEqual(first, second)
        self.assertEqual(len(roots), 4)
        rendered = repr(first)
        for leaked in roots + [self.store, RETRY_RULE, CHANGE_RULE, "# demo"]:
            self.assertNotIn(leaked, rendered)


if __name__ == "__main__":
    unittest.main()
