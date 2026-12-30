import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from commitverdict.skill_versions import (  # noqa: E402
    MAX_BYTES,
    StoreError,
    export,
    list_candidates,
    list_versions,
    propose,
    snapshot,
)

V1 = "---\nname: demo\n---\n# Demo skill\r\nSynthetic text \u00e9\u2713\n".encode("utf-8")
V2 = b"---\nname: demo\n---\n# Demo skill v2\n"
V3 = b"---\nname: demo\n---\n# Demo skill v3\n"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def record(base: str, candidate: str) -> bytes:
    return f'{{"base":"{base}","candidate":"{candidate}","version":1}}\n'.encode()


class SkillVersionsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.store = self.tmp / "store"

    def skill_file(self, data: bytes, name: str = "SKILL.md") -> str:
        path = self.tmp / name
        path.write_bytes(data)
        return str(path)

    def stage(self, slug: str = "demo"):
        base = snapshot(str(self.store), slug, self.skill_file(V1))
        candidate = propose(str(self.store), slug, base, self.skill_file(V2, "draft.md"))
        return base, candidate, self.store / slug

    def tree(self):
        return {
            str(p.relative_to(self.store)): None if p.is_dir() else p.read_bytes()
            for p in sorted(self.store.rglob("*"))
        }

    def test_propose_stages_candidate_with_lineage(self):
        base, cand, skill_dir = self.stage()
        self.assertEqual(cand, sha(V2))
        self.assertEqual((skill_dir / f"{cand}.md").read_bytes(), V2)
        rec = skill_dir / "candidates" / f"{base}-{cand}.json"
        self.assertEqual(rec.read_bytes(), record(base, cand))
        self.assertEqual(json.loads(rec.read_bytes()), {"version": 1, "base": base, "candidate": cand})
        for path in (skill_dir / "candidates", rec):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0)
        self.assertEqual(list_candidates(str(self.store), "demo"), [(base, cand)])
        self.assertEqual(list_versions(str(self.store), "demo"), sorted([(base, len(V1)), (cand, len(V2))]))

        draft = self.skill_file(V2, "draft.md")
        self.assertEqual(propose(str(self.store), "demo", base, draft), cand)
        self.assertEqual(os.listdir(skill_dir / "candidates"), [rec.name])
        self.assertEqual(rec.read_bytes(), record(base, cand))

        other = snapshot(str(self.store), "demo", self.skill_file(V3))
        self.assertEqual(propose(str(self.store), "demo", other, draft), cand)
        self.assertEqual(list_candidates(str(self.store), "demo"), sorted([(base, cand), (other, cand)]))
        self.assertEqual((skill_dir / f"{cand}.md").read_bytes(), V2)

    def test_propose_rejects_unknown_or_equal_base_before_writing(self):
        draft = self.skill_file(V2, "draft.md")
        with self.assertRaises(StoreError):
            propose(str(self.store), "demo", sha(V1), draft)
        self.assertFalse(self.store.exists())

        base = snapshot(str(self.store), "demo", self.skill_file(V1))
        snapshot(str(self.store), "other", self.skill_file(V3))
        cases = {
            "equal": ("demo", base, self.skill_file(V1, "same.md")),
            "other-skill-base": ("demo", sha(V3), draft),
            "unknown": ("demo", sha(b"never stored"), draft),
            "invalid": ("demo", base[:-1], draft),
            "empty-draft": ("demo", base, self.skill_file(b"", "empty.md")),
            "bad-utf8": ("demo", base, self.skill_file(b"ok \xff", "bad.md")),
            "missing-skill": ("nope", base, draft),
        }
        before = self.tree()
        for label, (slug, base_arg, source) in cases.items():
            with self.subTest(case=label):
                with self.assertRaises(StoreError):
                    propose(str(self.store), slug, base_arg, source)
                self.assertEqual(self.tree(), before)

        (self.store / "demo" / f"{base}.md").write_bytes(b"tampered")
        before = self.tree()
        with self.assertRaises(StoreError):
            propose(str(self.store), "demo", base, draft)
        self.assertEqual(self.tree(), before)

    def test_conflicting_or_corrupt_record_fails_closed(self):
        base, cand, skill_dir = self.stage()
        rec = skill_dir / "candidates" / f"{base}-{cand}.json"
        draft = self.skill_file(V2, "draft.md")
        canonical = {"version": 1, "base": base, "candidate": cand}
        variants = {
            "pretty": json.dumps(canonical, indent=2).encode(),
            "version": record(base, cand).replace(b'"version":1', b'"version":2'),
            "swapped": record(cand, base),
            "extra": json.dumps({**canonical, "note": "x"}, sort_keys=True, separators=(",", ":")).encode() + b"\n",
            "truncated": record(base, cand)[:-1],
            "empty": b"",
        }
        for label, content in variants.items():
            with self.subTest(case=label):
                rec.write_bytes(content)
                with self.assertRaises(StoreError):
                    propose(str(self.store), "demo", base, draft)
                with self.assertRaises(StoreError):
                    list_candidates(str(self.store), "demo")
                self.assertEqual(rec.read_bytes(), content)

        rec.unlink()
        good = self.tmp / "good.json"
        good.write_bytes(record(base, cand))
        rec.symlink_to(good)
        with self.assertRaises(StoreError):
            propose(str(self.store), "demo", base, draft)
        with self.assertRaises(StoreError):
            list_candidates(str(self.store), "demo")
        self.assertTrue(rec.is_symlink())

        rec.unlink()
        rec.mkdir()
        with self.assertRaises(StoreError):
            propose(str(self.store), "demo", base, draft)
        with self.assertRaises(StoreError):
            list_candidates(str(self.store), "demo")

        fresh = snapshot(str(self.store), "fresh", self.skill_file(V1))
        cdir = self.store / "fresh" / "candidates"
        cdir.mkdir()
        (cdir / f"{fresh}-{sha(V2)}.json").write_bytes(b"{}")
        with self.assertRaises(StoreError):
            propose(str(self.store), "fresh", fresh, draft)
        self.assertFalse((self.store / "fresh" / f"{sha(V2)}.md").exists())

        linked = snapshot(str(self.store), "linked", self.skill_file(V1))
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (self.store / "linked" / "candidates").symlink_to(elsewhere)
        with self.assertRaises(StoreError):
            propose(str(self.store), "linked", linked, draft)
        with self.assertRaises(StoreError):
            list_candidates(str(self.store), "linked")
        self.assertEqual(os.listdir(elsewhere), [])

    def test_listing_fails_on_tampered_markers_or_blobs(self):
        def tampered_blob(base, cand, d):
            (d / f"{cand}.md").write_bytes(b"tampered")

        def missing_base(base, cand, d):
            (d / f"{base}.md").unlink()

        def missing_candidate(base, cand, d):
            (d / f"{cand}.md").unlink()

        def junk_entry(base, cand, d):
            (d / "candidates" / "notes.txt").write_bytes(b"x")

        def uppercase_name(base, cand, d):
            # Two hops: a direct case-only rename is a no-op on case-insensitive APFS.
            cdir = d / "candidates"
            upper = f"{base.upper()}-{cand}.json"
            (cdir / f"{base}-{cand}.json").rename(cdir / "hop.json")
            (cdir / "hop.json").rename(cdir / upper)
            self.assertEqual(os.listdir(cdir), [upper])

        def self_lineage(base, cand, d):
            (d / "candidates" / f"{base}-{base}.json").write_bytes(record(base, base))

        def orphan_record(base, cand, d):
            (d / "candidates" / f"{base}-{sha(V3)}.json").write_bytes(record(base, sha(V3)))

        for mutate in (tampered_blob, missing_base, missing_candidate, junk_entry,
                       uppercase_name, self_lineage, orphan_record):
            slug = mutate.__name__.replace("_", "-")
            with self.subTest(case=slug):
                base, cand, skill_dir = self.stage(slug)
                self.assertEqual(list_candidates(str(self.store), slug), [(base, cand)])
                mutate(base, cand, skill_dir)
                with self.assertRaises(StoreError):
                    list_candidates(str(self.store), slug)

    def test_candidates_listing_is_read_only_and_ignores_plain_versions(self):
        self.assertEqual(list_candidates(str(self.store), "demo"), [])
        self.assertFalse(self.store.exists())

        snapshot(str(self.store), "demo", self.skill_file(V1))
        snapshot(str(self.store), "demo", self.skill_file(V2))
        self.assertEqual(list_candidates(str(self.store), "demo"), [])
        self.assertFalse((self.store / "demo" / "candidates").exists())

        propose(str(self.store), "demo", sha(V1), self.skill_file(V3, "draft.md"))
        before = self.tree()
        for _ in range(2):
            self.assertEqual(list_candidates(str(self.store), "demo"), [(sha(V1), sha(V3))])
        self.assertEqual(self.tree(), before)

    def test_snapshot_is_idempotent_and_exact(self):
        source = self.skill_file(V1)
        first = snapshot(str(self.store), "demo", source)
        second = snapshot(str(self.store), "demo", source)
        self.assertEqual(first, sha(V1))
        self.assertEqual(second, first)
        self.assertEqual((self.store / "demo" / f"{first}.md").read_bytes(), V1)
        self.assertEqual(os.listdir(self.store / "demo"), [f"{first}.md"])

    def test_multiple_versions_listed_and_old_version_exported(self):
        old = snapshot(str(self.store), "demo", self.skill_file(V1))
        new = snapshot(str(self.store), "demo", self.skill_file(V2))
        expected = sorted([(old, len(V1)), (new, len(V2))])
        self.assertEqual(list_versions(str(self.store), "demo"), expected)

        out = self.tmp / "restored.md"
        export(str(self.store), "demo", old, str(out))
        self.assertEqual(out.read_bytes(), V1)
        self.assertEqual(list_versions(str(self.store), "demo"), expected)
        self.assertEqual(len(os.listdir(self.store / "demo")), 2)

    def test_export_never_overwrites(self):
        digest = snapshot(str(self.store), "demo", self.skill_file(V1))
        out = self.tmp / "existing.md"
        out.write_bytes(b"keep")
        with self.assertRaises(StoreError):
            export(str(self.store), "demo", digest, str(out))
        self.assertEqual(out.read_bytes(), b"keep")

        dangling = self.tmp / "dangling.md"
        target = self.tmp / "target.md"
        dangling.symlink_to(target)
        with self.assertRaises(StoreError):
            export(str(self.store), "demo", digest, str(dangling))
        self.assertFalse(target.exists())
        self.assertEqual([p for p in os.listdir(self.tmp) if p.startswith(".tmp-")], [])

    def test_corrupt_version_is_detected_and_not_repaired(self):
        source = self.skill_file(V1)
        digest = snapshot(str(self.store), "demo", source)
        stored = self.store / "demo" / f"{digest}.md"
        stored.write_bytes(b"tampered")

        with self.assertRaises(StoreError):
            list_versions(str(self.store), "demo")
        with self.assertRaises(StoreError):
            export(str(self.store), "demo", digest, str(self.tmp / "out.md"))
        with self.assertRaises(StoreError):
            snapshot(str(self.store), "demo", source)
        self.assertEqual(stored.read_bytes(), b"tampered")
        self.assertFalse((self.tmp / "out.md").exists())

    def test_injected_versions_with_matching_hash_are_corrupt(self):
        oversized = b"a" * (MAX_BYTES + 1) + b" hidden tail"
        cases = {
            "empty": (b"", sha(b"")),
            "badutf8": (b"ok \xff", sha(b"ok \xff")),
            "oversized": (oversized, sha(oversized[: MAX_BYTES + 1])),
        }
        for slug, (content, digest) in cases.items():
            with self.subTest(case=slug):
                skill_dir = self.store / slug
                skill_dir.mkdir(parents=True)
                (skill_dir / f"{digest}.md").write_bytes(content)
                out = self.tmp / f"{slug}.md"
                with self.assertRaises(StoreError):
                    list_versions(str(self.store), slug)
                with self.assertRaises(StoreError):
                    export(str(self.store), slug, digest, str(out))
                self.assertFalse(out.exists())

    def test_new_paths_are_private_and_existing_dirs_untouched(self):
        digest = snapshot(str(self.store), "demo", self.skill_file(V1))
        out = self.tmp / "exported.md"
        export(str(self.store), "demo", digest, str(out))
        for path in (self.store, self.store / "demo", self.store / "demo" / f"{digest}.md", out):
            with self.subTest(path=path.name):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0)

        shared = self.tmp / "shared"
        shared.mkdir()
        shared.chmod(0o755)
        snapshot(str(shared), "demo", self.skill_file(V1))
        self.assertEqual(stat.S_IMODE(shared.stat().st_mode), 0o755)

    def test_export_rejects_symlinked_output_parent(self):
        digest = snapshot(str(self.store), "demo", self.skill_file(V1))
        real = self.tmp / "real"
        real.mkdir()
        link = self.tmp / "link"
        link.symlink_to(real)
        for out in (f"{link}/out.md", f"{link}//out.md"):
            with self.subTest(out=out):
                with self.assertRaises(StoreError):
                    export(str(self.store), "demo", digest, out)
        self.assertEqual(os.listdir(real), [])

    def test_bounds_and_utf8(self):
        for data in (b"", b"a" * (MAX_BYTES + 1), b"\xff\xfe bad", b"ok \xc3"):
            with self.subTest(size=len(data)):
                with self.assertRaises(StoreError):
                    snapshot(str(self.store), "demo", self.skill_file(data))
        self.assertFalse(self.store.exists())

        largest = b"a" * MAX_BYTES
        digest = snapshot(str(self.store), "demo", self.skill_file(largest))
        self.assertEqual(list_versions(str(self.store), "demo"), [(digest, MAX_BYTES)])

    def test_missing_paths(self):
        with self.assertRaises(StoreError):
            snapshot(str(self.store), "demo", str(self.tmp / "missing.md"))
        self.assertEqual(list_versions(str(self.store), "demo"), [])
        with self.assertRaises(StoreError):
            export(str(self.store), "demo", sha(V1), str(self.tmp / "out.md"))
        self.assertFalse(self.store.exists())

        with self.assertRaises(StoreError):
            snapshot(str(self.tmp / "no" / "store"), "demo", self.skill_file(V1))

        digest = snapshot(str(self.store), "demo", self.skill_file(V1))
        self.assertEqual(list_versions(str(self.store), "other"), [])
        self.assertFalse((self.store / "other").exists())
        with self.assertRaises(StoreError):
            export(str(self.store), "demo", sha(V2), str(self.tmp / "out.md"))
        with self.assertRaises(StoreError):
            export(str(self.store), "demo", digest, str(self.tmp / "nodir" / "out.md"))

    def test_rejects_invalid_slug_and_hash(self):
        source = self.skill_file(V1)
        for slug in ("", ".", "..", "../escape", "a/b", "Demo", "demo\n", "-x", "a" * 65):
            with self.subTest(slug=slug):
                with self.assertRaises(StoreError):
                    snapshot(str(self.store), slug, source)
                with self.assertRaises(StoreError):
                    list_versions(str(self.store), slug)
        self.assertFalse(self.store.exists())

        digest = snapshot(str(self.store), "demo", source)
        for bad in (digest.upper(), digest[:-1], digest + "0", "../" + digest[3:], digest + ".md"):
            with self.subTest(version=bad):
                with self.assertRaises(StoreError):
                    export(str(self.store), "demo", bad, str(self.tmp / "out.md"))
        self.assertFalse((self.tmp / "out.md").exists())

    def test_rejects_symlinks_and_nonregular_input(self):
        real = self.skill_file(V1)
        link = self.tmp / "link.md"
        link.symlink_to(real)
        with self.assertRaises(StoreError):
            snapshot(str(self.store), "demo", str(link))
        with self.assertRaises(StoreError):
            snapshot(str(self.store), "demo", str(self.tmp))
        fifo = self.tmp / "fifo"
        os.mkfifo(fifo)
        with self.assertRaises(StoreError):
            snapshot(str(self.store), "demo", str(fifo))

        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        root_link = self.tmp / "root-link"
        root_link.symlink_to(elsewhere)
        for store in (str(root_link), str(root_link) + "/"):
            with self.subTest(store=store):
                with self.assertRaises(StoreError):
                    snapshot(store, "demo", real)
                with self.assertRaises(StoreError):
                    list_versions(store, "demo")
        self.assertEqual(os.listdir(elsewhere), [])

        self.store.mkdir()
        (self.store / "demo").symlink_to(elsewhere)
        with self.assertRaises(StoreError):
            snapshot(str(self.store), "demo", real)
        with self.assertRaises(StoreError):
            list_versions(str(self.store), "demo")
        self.assertEqual(os.listdir(elsewhere), [])

        (self.store / "real").mkdir()
        (self.store / "real" / f"{sha(V1)}.md").symlink_to(real)
        with self.assertRaises(StoreError):
            list_versions(str(self.store), "real")
        with self.assertRaises(StoreError):
            export(str(self.store), "real", sha(V1), str(self.tmp / "out.md"))
        self.assertFalse((self.tmp / "out.md").exists())

    def test_concurrent_snapshots_of_same_version(self):
        source = self.skill_file(V1)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: snapshot(str(self.store), "demo", source), range(16)))
        self.assertEqual(set(results), {sha(V1)})
        self.assertEqual(os.listdir(self.store / "demo"), [f"{sha(V1)}.md"])

    def run_cli(self, *args, home=None):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        if home is not None:
            env["HOME"] = str(home)
        return subprocess.run(
            [sys.executable, "-m", "commitverdict.skill_versions", *args],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
        )

    def test_shared_default_and_archive_keep_active_skill_unchanged(self):
        home = self.tmp / "home"
        shared = home / ".agents" / "skills"
        active = shared / "demo" / "SKILL.md"
        active.parent.mkdir(parents=True)
        active.write_bytes(V1)
        args = ("snapshot", "--skill", "demo")
        snap = self.run_cli(*args, home=home)
        self.assertEqual((snap.returncode, snap.stdout.strip()), (0, sha(V1)), snap.stderr)
        self.assertEqual(active.read_bytes(), V1)
        archive = shared / "archive"
        self.assertEqual((archive / "demo" / f"{sha(V1)}.md").read_bytes(), V1)
        self.assertEqual(list(archive.rglob("SKILL.md")), [])
        active.write_bytes(V2)
        self.assertEqual(self.run_cli(*args, home=home).stdout.strip(), sha(V2))
        out = self.tmp / "previous.md"
        export_args = ("export", "--skill", "demo", "--version", sha(V1), "--out", str(out))
        self.assertEqual(self.run_cli(*export_args, home=home).returncode, 0)
        self.assertEqual(out.read_bytes(), V1)
        self.assertEqual(active.read_bytes(), V2)
        self.assertNotEqual(self.run_cli("snapshot", "--skill", "archive", home=home).returncode, 0)

    def test_cli_propose_and_candidates_keep_active_skill_unchanged(self):
        home = self.tmp / "home"
        shared = home / ".agents" / "skills"
        active = shared / "demo" / "SKILL.md"
        active.parent.mkdir(parents=True)
        active.write_bytes(V1)
        base = sha(V1)
        self.assertEqual(self.run_cli("snapshot", "--skill", "demo", home=home).returncode, 0)

        draft = self.skill_file(V2, "draft.md")
        proposed = self.run_cli("propose", "--skill", "demo", "--base", base, "--file", draft, home=home)
        self.assertEqual((proposed.returncode, proposed.stdout), (0, f"{sha(V2)}\n"), proposed.stderr)

        listed = self.run_cli("candidates", "--skill", "demo", home=home)
        self.assertEqual((listed.returncode, listed.stdout), (0, f"{base} {sha(V2)} staged\n"), listed.stderr)
        self.assertNotIn("Demo skill", listed.stdout)
        self.assertNotIn(str(home), listed.stdout)

        self.assertEqual(active.read_bytes(), V1)
        self.assertEqual(os.listdir(shared / "demo"), ["SKILL.md"])
        self.assertEqual(list((shared / "archive").rglob("SKILL.md")), [])

        old = self.run_cli("list", "--skill", "demo", home=home)
        expected = sorted([(base, len(V1)), (sha(V2), len(V2))])
        self.assertEqual(old.stdout, "".join(f"{d} {n}\n" for d, n in expected))

        marker = "secret-marker-path"
        failures = (
            ("--base", base, "--file", self.skill_file(V1, f"{marker}.md")),
            ("--base", sha(V3), "--file", draft),
        )
        for extra in failures:
            with self.subTest(args=extra[:2]):
                failed = self.run_cli("propose", "--skill", "demo", *extra, home=home)
                self.assertEqual(failed.returncode, 1)
                self.assertEqual(failed.stdout, "")
                self.assertNotIn(marker, failed.stderr)
                self.assertEqual(len(failed.stderr.splitlines()), 1)
        self.assertEqual(self.run_cli("candidates", "--skill", "demo", home=home).stdout, listed.stdout)
        self.assertEqual(active.read_bytes(), V1)

    def test_cli_round_trip_and_concise_errors(self):
        store = str(self.store)
        snap = self.run_cli("snapshot", "--store", store, "--skill", "demo", "--file", self.skill_file(V1))
        self.assertEqual(snap.returncode, 0, snap.stderr)
        self.assertEqual(snap.stdout, f"{sha(V1)}\n")

        listed = self.run_cli("list", "--store", store, "--skill", "demo")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(listed.stdout, f"{sha(V1)} {len(V1)}\n")

        out = self.tmp / "exported.md"
        args = ("export", "--store", store, "--skill", "demo", "--version", sha(V1), "--out", str(out))
        exported = self.run_cli(*args)
        self.assertEqual(exported.returncode, 0, exported.stderr)
        self.assertEqual(out.read_bytes(), V1)

        again = self.run_cli(*args)
        self.assertEqual(again.returncode, 1)
        self.assertNotIn(str(self.tmp), again.stderr)

        marker = "secret-marker-path"
        missing = self.run_cli("snapshot", "--store", store, "--skill", "demo", "--file", str(self.tmp / marker))
        self.assertEqual(missing.returncode, 1)
        self.assertNotIn(marker, missing.stderr)
        self.assertEqual(len(missing.stderr.splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
