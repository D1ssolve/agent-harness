import copy
import dataclasses
import fcntl
import hashlib
import json
import os
import secrets
import stat
import tempfile
import unittest
from unittest.mock import patch

from commitverdict import skill_release, skill_trial, skill_versions
from commitverdict.skill_release import ReleaseError

SLUG = "demo"
BASE = b"# demo\nbase instructions\n"
CANDIDATE = b"# demo\ncandidate instructions\n"
PLAN = hashlib.sha256(b"live plan v1").hexdigest()
RETRY = "retry-unchanged-request"
CHANGED = "changed-acceptance-criterion"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def outcomes(retry=(True, True), changed=(True, True)):
    return {
        RETRY: {"request_id reused": retry[0], "run_id reused": retry[1]},
        CHANGED: {"request_id distinct": changed[0], "run_id distinct": changed[1]},
    }


def receipt(base, candidate, base_cases=None, candidate_cases=None):
    def arm(snapshot, cases):
        return {"snapshot": snapshot, "plan": PLAN, "status": "terminal", "cases": cases}

    return {
        "schema": 1,
        "mode": "live-paired",
        "verification": "independent",
        "slug": SLUG,
        "base": base,
        "candidate": candidate,
        "plan": PLAN,
        "arms": {
            "base": arm(base, base_cases or outcomes(retry=(False, True))),
            "candidate": arm(candidate, candidate_cases or outcomes()),
        },
    }


def encode(doc) -> bytes:
    return json.dumps(doc).encode("utf-8")


class SkillReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.root = os.path.join(self.tmp, "skills")
        self.skill_dir = os.path.join(self.root, SLUG)
        self.active = os.path.join(self.skill_dir, "SKILL.md")
        self.store = os.path.join(self.tmp, "archive")
        os.makedirs(self.skill_dir)
        self.write(self.active, BASE)
        os.chmod(self.active, 0o640)
        self.base = skill_versions.snapshot(self.store, SLUG, self.active)
        draft = os.path.join(self.tmp, "draft.md")
        self.write(draft, CANDIDATE)
        self.candidate = skill_versions.propose(self.store, SLUG, self.base, draft)
        self.releases = os.path.join(self.store, SLUG, "releases")

    @staticmethod
    def write(path, data):
        with open(path, "wb") as handle:
            handle.write(data)

    @staticmethod
    def read(path):
        with open(path, "rb") as handle:
            return handle.read()

    def good(self):
        return receipt(self.base, self.candidate)

    def activate(self, data, plan=PLAN, pin=None):
        return skill_release.activate(
            self.root, self.store, SLUG, data, receipt_sha256=pin or sha(data), plan_sha256=plan
        )

    def rollback(self, data, plan=PLAN, base=None, candidate=None):
        return skill_release.rollback(
            self.root, self.store, SLUG,
            base=base or self.base, candidate=candidate or self.candidate,
            plan_sha256=plan, receipt_sha256=sha(data),
        )

    def assertRejects(self, fragment, call, *args, **kwargs):
        with self.assertRaises(ReleaseError) as caught:
            call(*args, **kwargs)
        self.assertIn(fragment, str(caught.exception))

    def assertUntouched(self, active=BASE):
        self.assertEqual(self.read(self.active), active)
        self.assertEqual(os.listdir(self.skill_dir), ["SKILL.md"])
        self.assertFalse(os.path.exists(self.releases))
        self.assertEqual(self.read(os.path.join(self.store, SLUG, self.base + ".md")), BASE)

    def test_eligible_lifecycle_activates_and_rolls_back_exact_bytes(self):
        data = encode(self.good())
        verdict = skill_release.check_eligibility(
            self.store, SLUG, data, receipt_sha256=sha(data), plan_sha256=PLAN
        )
        self.assertEqual(verdict.improved, (f"{RETRY}/request_id reused",))
        self.assertEqual((verdict.base, verdict.candidate, verdict.receipt), (self.base, self.candidate, sha(data)))
        self.assertUntouched()

        release = self.activate(data)
        self.assertEqual(release.action, "activated")
        self.assertEqual(self.read(self.active), CANDIDATE)
        self.assertEqual(stat.S_IMODE(os.stat(self.active).st_mode), 0o640)
        self.assertEqual(os.listdir(self.skill_dir), ["SKILL.md"])
        self.assertEqual(self.read(os.path.join(self.store, SLUG, self.base + ".md")), BASE)
        marker = json.loads(self.read(os.path.join(self.releases, release.marker)))
        self.assertEqual(marker["kind"], "authorization")
        self.assertEqual((marker["base"], marker["candidate"], marker["plan"], marker["receipt"]),
                         (self.base, self.candidate, PLAN, sha(data)))

        undone = self.rollback(data)
        self.assertEqual(undone.action, "rolled-back")
        self.assertEqual(self.read(self.active), BASE)
        self.assertEqual(stat.S_IMODE(os.stat(self.active).st_mode), 0o640)
        self.assertEqual(os.listdir(self.skill_dir), ["SKILL.md"])
        self.assertTrue(os.path.exists(os.path.join(self.releases, release.marker)))

        self.activate(data)
        self.assertEqual(self.read(self.active), CANDIDATE)

    def test_tie_and_regression_are_never_eligible(self):
        cases = {
            "tie": (outcomes(), outcomes(), "no False->True"),
            "equal aggregate": (outcomes(retry=(True, False)), outcomes(retry=(False, True)), "regresses"),
            "regression": (outcomes(), outcomes(changed=(True, False)), "regresses"),
            "improved but failing": (
                outcomes(retry=(False, False)), outcomes(retry=(True, False)), "fails a required check"
            ),
        }
        for label, (base_cases, candidate_cases, fragment) in cases.items():
            with self.subTest(label):
                data = encode(receipt(self.base, self.candidate, base_cases, candidate_cases))
                self.assertRejects(fragment, self.activate, data)
                self.assertUntouched()

    def test_malformed_or_untrusted_receipts_are_rejected(self):
        def edited(change):
            doc = copy.deepcopy(self.good())
            change(doc)
            return encode(doc)

        cand_cases = lambda doc: doc["arms"]["candidate"]["cases"]  # noqa: E731
        cases = {
            "offline mode": (edited(lambda d: d.update(mode="offline-synthetic")), "offline synthetic"),
            "other mode": (edited(lambda d: d.update(mode="live")), "must be live-paired"),
            "unreviewed": (edited(lambda d: d.update(verification="unreviewed")), "not independently verified"),
            "supplied verdict": (edited(lambda d: d.update(verdict="improved")), "missing or extra fields"),
            "aggregate counts": (edited(lambda d: d["arms"]["candidate"].update(score=4)), "missing or extra"),
            "duplicate key": (encode(self.good())[:-1] + b', "mode": "live-paired"}', "duplicate key"),
            "duplicate case": (
                encode(self.good()).replace(
                    f'"cases": {{"{RETRY}"'.encode(), f'"cases": {{"{RETRY}": {{}}, "{RETRY}"'.encode(), 1
                ),
                "duplicate key",
            ),
            "missing case": (edited(lambda d: cand_cases(d).pop(CHANGED)), "missing or extra fields"),
            "extra case": (edited(lambda d: cand_cases(d).update(other={})), "missing or extra fields"),
            "missing check": (edited(lambda d: cand_cases(d)[RETRY].pop("run_id reused")), "missing or extra"),
            "extra check": (edited(lambda d: cand_cases(d)[RETRY].update(extra=True)), "missing or extra"),
            "wrong check name": (
                edited(lambda d: cand_cases(d).update({CHANGED: outcomes()[RETRY]})), "missing or extra"
            ),
            "integer outcome": (edited(lambda d: cand_cases(d)[RETRY].update({"run_id reused": 1})), "boolean"),
            "string outcome": (edited(lambda d: cand_cases(d)[RETRY].update({"run_id reused": "true"})), "boolean"),
            "not terminal": (edited(lambda d: d["arms"]["base"].update(status="pending")), "not terminal"),
            "schema bool": (edited(lambda d: d.update(schema=True)), "unsupported receipt schema"),
            "schema 2": (edited(lambda d: d.update(schema=2)), "unsupported receipt schema"),
            "not json": (b"not json", "not valid JSON"),
            "nan": (b'{"schema": NaN}', "not valid JSON"),
            "not utf-8": (b"\xff\xfe", "not valid JSON"),
            "array": (b"[]", "missing or extra fields"),
            "oversized": (b" " * (skill_release.MAX_RECEIPT_BYTES + 1), "exceeds 64 KiB"),
            "bad digest": (edited(lambda d: d.update(plan=PLAN.upper())), "not a SHA-256"),
        }
        for label, (data, fragment) in cases.items():
            with self.subTest(label):
                self.assertRejects(fragment, self.activate, data)
                self.assertUntouched()
        with self.subTest("not bytes"):
            self.assertRejects("exact bytes", self.activate, self.good(), pin=sha(b"x"))
            self.assertUntouched()

    def test_receipt_plan_and_pair_mismatches_are_rejected(self):
        data = encode(self.good())
        other = sha(b"other")

        def edited(change):
            doc = copy.deepcopy(self.good())
            change(doc)
            return encode(doc)

        def reversed_pair(doc):
            doc["base"], doc["candidate"] = self.candidate, self.base
            doc["arms"]["base"]["snapshot"], doc["arms"]["candidate"]["snapshot"] = self.candidate, self.base

        def unregistered(doc):
            doc["candidate"] = doc["arms"]["candidate"]["snapshot"] = other

        attempts = {
            "receipt pin": (lambda: self.activate(data, pin=other), "operator-pinned SHA-256"),
            "malformed pin": (lambda: self.activate(data, pin="abc"), "SHA-256 hex digests"),
            "plan pin": (lambda: self.activate(data, plan=other), "operator-pinned plan"),
            "arm plan": (
                lambda: self.activate(edited(lambda d: d["arms"]["base"].update(plan=other))), "base arm plan"
            ),
            "arm snapshot": (
                lambda: self.activate(edited(lambda d: d["arms"]["candidate"].update(snapshot=self.base))),
                "candidate arm snapshot",
            ),
            "identical": (
                lambda: self.activate(edited(lambda d: d.update(candidate=self.base))), "identical"
            ),
            "other slug": (lambda: self.activate(edited(lambda d: d.update(slug="other"))), "different skill"),
            "reversed pair": (lambda: self.activate(edited(reversed_pair)), "registered candidate pair"),
            "unregistered pair": (lambda: self.activate(edited(unregistered)), "registered candidate pair"),
        }
        for label, (call, fragment) in attempts.items():
            with self.subTest(label):
                self.assertRejects(fragment, call)
                self.assertUntouched()

    def test_archive_corruption_blocks_activation_and_rollback(self):
        data = encode(self.good())
        archived = os.path.join(self.store, SLUG, self.base + ".md")
        self.write(archived, b"tampered\n")
        self.assertRejects("corrupt", self.activate, data)
        self.assertEqual(self.read(self.active), BASE)
        self.assertFalse(os.path.exists(self.releases))

        self.write(archived, BASE)
        self.activate(data)
        self.write(archived, b"tampered\n")
        self.assertRejects("corrupt", self.rollback, data)
        self.assertEqual(self.read(self.active), CANDIDATE)
        self.assertEqual(os.listdir(self.skill_dir), ["SKILL.md"])

    def test_changed_active_file_is_never_overwritten(self):
        data = encode(self.good())
        self.write(self.active, b"local edit\n")
        self.assertRejects("does not match the approved base", self.activate, data)
        self.assertUntouched(active=b"local edit\n")

        self.write(self.active, BASE)
        self.activate(data)
        self.write(self.active, b"edited after release\n")
        self.assertRejects("refusing to overwrite drift", self.rollback, data)
        self.assertEqual(self.read(self.active), b"edited after release\n")
        self.assertEqual(os.listdir(self.skill_dir), ["SKILL.md"])

    def test_rollback_requires_the_matching_release_marker(self):
        data = encode(self.good())
        self.write(self.active, CANDIDATE)
        self.assertRejects("no matching release marker", self.rollback, data)
        self.assertEqual(self.read(self.active), CANDIDATE)

        self.write(self.active, BASE)
        self.activate(data)
        self.assertRejects("no matching release marker", self.rollback, data, plan=sha(b"other plan"))
        self.assertRejects(
            "registered candidate pair", self.rollback, data, base=self.candidate, candidate=self.base
        )
        self.assertEqual(self.read(self.active), CANDIDATE)

        marker = os.path.join(self.releases, os.listdir(self.releases)[0])
        self.write(marker, b"{}\n")
        self.assertRejects("release marker is corrupt", self.rollback, data)
        self.assertEqual(self.read(self.active), CANDIDATE)

    def test_symlinks_are_refused(self):
        data = encode(self.good())
        outside = os.path.join(self.tmp, "outside.md")
        self.write(outside, BASE)
        os.unlink(self.active)
        os.symlink(outside, self.active)
        self.assertRejects("not a symlink", self.activate, data)
        self.assertEqual(self.read(outside), BASE)
        self.assertTrue(os.path.islink(self.active))
        self.assertFalse(os.path.exists(self.releases))

        os.unlink(self.active)
        self.write(self.active, BASE)
        real_dir = os.path.join(self.tmp, "real-demo")
        os.rename(self.skill_dir, real_dir)
        os.symlink(real_dir, self.skill_dir)
        self.assertRejects("not a symlink", self.activate, data)
        self.assertEqual(self.read(os.path.join(real_dir, "SKILL.md")), BASE)
        self.assertEqual(os.listdir(real_dir), ["SKILL.md"])

        os.unlink(self.skill_dir)
        os.rename(real_dir, self.skill_dir)
        link_root = os.path.join(self.tmp, "skills-link")
        os.symlink(self.root, link_root)
        self.assertRejects(
            "not a symlink", skill_release.activate, link_root, self.store, SLUG, data,
            receipt_sha256=sha(data), plan_sha256=PLAN,
        )
        self.assertUntouched()

    def test_overlapping_or_implicit_roots_are_refused(self):
        data = encode(self.good())
        for label, root, store in (
            ("store inside active skill", self.root, self.skill_dir),
            ("root inside store", os.path.join(self.store, SLUG), self.store),
            ("same path", self.store, self.store),
            ("relative root", "skills", self.store),
        ):
            with self.subTest(label):
                with self.assertRaises(ReleaseError):
                    skill_release.activate(root, store, SLUG, data, receipt_sha256=sha(data), plan_sha256=PLAN)
                self.assertUntouched()

    def test_reserved_nested_archive_supports_activation_and_rollback(self):
        store = os.path.join(self.root, "archive")
        os.rename(self.store, store)
        self.store = store
        data = encode(self.good())
        self.activate(data)
        self.assertEqual(self.read(self.active), CANDIDATE)
        self.rollback(data)
        self.assertEqual(self.read(self.active), BASE)

    def test_drift_after_staging_is_checked_again_before_replace(self):
        data = encode(self.good())
        write_marker = skill_release._write_marker

        def observe_external_edit(*args):
            write_marker(*args)
            self.write(self.active, b"editor changed active file\n")

        with patch.object(skill_release, "_write_marker", side_effect=observe_external_edit):
            self.assertRejects("does not match the approved base", self.activate, data)
        self.assertEqual(self.read(self.active), b"editor changed active file\n")
        self.assertEqual(os.listdir(self.skill_dir), ["SKILL.md"])

    def test_held_lock_fails_before_change(self):
        data = encode(self.good())
        fd = os.open(self.skill_dir, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assertRejects("lock is held", self.activate, data)
        finally:
            os.close(fd)
        self.assertUntouched()

    def test_offline_comparison_never_activates(self):
        def load(ctx):
            path = os.path.realpath(os.path.join(ctx.root, "skills", ctx.slug, "SKILL.md"))
            return skill_trial.LoadEvidence(resolved_path=path, content=self.read(path))

        def replay(ctx):
            fixed = ctx.skill == CANDIDATE
            if ctx.case.expect_same_ids:
                second = skill_trial.RunEvent(1, "req-1" if fixed else "req-2", "run-1")
            else:
                second = skill_trial.RunEvent(1, "req-2", "run-2")
            return [skill_trial.RunEvent(0, "req-1", "run-1"), second]

        report = skill_trial.run_trial(self.store, SLUG, self.base, self.candidate, load=load, replay=replay)
        self.assertEqual(report.overall, "improved")
        data = encode(dataclasses.asdict(report))
        self.assertRejects("offline synthetic", self.activate, data)
        self.assertRejects("exact bytes", self.activate, report, pin=secrets.token_hex(32))
        self.assertUntouched()


if __name__ == "__main__":
    unittest.main()
