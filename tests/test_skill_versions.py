import hashlib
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

from harness.skill_versions import (  # noqa: E402
    MAX_BYTES,
    StoreError,
    export,
    list_versions,
    snapshot,
)

V1 = "---\nname: demo\n---\n# Demo skill\r\nSynthetic text \u00e9\u2713\n".encode("utf-8")
V2 = b"---\nname: demo\n---\n# Demo skill v2\n"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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
            [sys.executable, "-m", "harness.skill_versions", *args],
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
