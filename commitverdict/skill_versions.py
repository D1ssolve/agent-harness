"""Content-addressed snapshot store for SKILL.md files.

Layout: <store>/<slug>/<sha256>.md holding the exact submitted UTF-8 bytes.
Versions are immutable and never overwritten. There is no active pointer:
deciding which version is in use is left to a later policy, and exporting an
old version is the recovery path.

A candidate is a supplied draft staged against an archived base version: its
bytes are stored as a normal version and an immutable lineage record
<store>/<slug>/candidates/<base>-<candidate>.json links the two. Staging never
activates anything.

Usage:
    python -m commitverdict.skill_versions snapshot --skill SLUG
    python -m commitverdict.skill_versions list --skill SLUG
    python -m commitverdict.skill_versions export --skill SLUG --version SHA256 --out PATH
    python -m commitverdict.skill_versions propose --skill SLUG --base SHA256 --file DRAFT
    python -m commitverdict.skill_versions candidates --skill SLUG

Default source: ~/.agents/skills/<slug>/SKILL.md.
Default store: ~/.agents/skills/archive (overridable with --store).
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import secrets
import stat
import sys

MAX_BYTES = 256 * 1024
_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_VERSION_FILE = re.compile(r"([0-9a-f]{64})\.md")
_CANDIDATES = "candidates"
_CANDIDATE_FILE = re.compile(r"([0-9a-f]{64})-([0-9a-f]{64})\.json")
_TMP_FILE = re.compile(r"\.tmp-[0-9a-f]{32}")
_CORRUPT_RECORD = "candidate record is corrupt"
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _CLOEXEC
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _CLOEXEC
_TMP_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _CLOEXEC


class StoreError(Exception):
    """Failure with a fixed message that never embeds paths or file content."""


def _check_slug(slug: str) -> None:
    if slug == "archive" or not _SLUG.fullmatch(slug):
        raise StoreError("invalid skill slug")


def _check_digest(digest: str) -> None:
    if not _DIGEST.fullmatch(digest):
        raise StoreError("invalid version hash")


def _read_regular(path: str, dir_fd: int | None, rejected: str) -> bytes:
    try:
        fd = os.open(path, _READ_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENXIO):
            raise StoreError(rejected) from None
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise StoreError(rejected)
        chunks: list[bytes] = []
        total = 0
        while total <= MAX_BYTES:
            chunk = os.read(fd, MAX_BYTES + 1 - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _content_problem(data: bytes) -> str | None:
    if not data:
        return "is empty"
    if len(data) > MAX_BYTES:
        return "exceeds 256 KiB"
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return "is not valid UTF-8"
    return None


def _read_input(source: str) -> bytes:
    try:
        data = _read_regular(source, None, "input must be a regular file, not a symlink")
    except (FileNotFoundError, NotADirectoryError):
        raise StoreError("input file not found") from None
    problem = _content_problem(data)
    if problem:
        raise StoreError(f"input {problem}")
    return data


def _read_version(skill_fd: int, digest: str) -> bytes:
    data = _read_regular(digest + ".md", skill_fd, "stored version is corrupt")
    if _content_problem(data) or hashlib.sha256(data).hexdigest() != digest:
        raise StoreError("stored version is corrupt")
    return data


def _read_known_version(skill_fd: int, digest: str) -> bytes:
    try:
        return _read_version(skill_fd, digest)
    except FileNotFoundError:
        raise StoreError("version not found") from None


def _candidate_record(base: str, candidate: str) -> bytes:
    record = {"version": 1, "base": base, "candidate": candidate}
    return (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def _read_candidate(candidates_fd: int, base: str, candidate: str) -> bool:
    """True if the lineage record exists in canonical form, False if absent."""
    try:
        data = _read_regular(f"{base}-{candidate}.json", candidates_fd, _CORRUPT_RECORD)
    except FileNotFoundError:
        return False
    if data != _candidate_record(base, candidate):
        raise StoreError(_CORRUPT_RECORD)
    return True


def _open_dir(name: str, dir_fd: int | None, create: bool, what: str) -> int | None:
    try:
        if create:
            try:
                os.mkdir(name, 0o700, dir_fd=dir_fd)
            except FileExistsError:
                pass
        return os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
    except FileNotFoundError:
        if create:
            raise StoreError(f"{what} parent not found") from None
        return None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise StoreError(f"{what} must be a directory, not a symlink") from None
        raise


def _open_skill(store: str, slug: str, create: bool) -> int | None:
    _check_slug(slug)
    # A trailing slash would make the kernel resolve a symlinked root.
    root = _open_dir(store.rstrip("/") or "/", None, create, "store")
    if root is None:
        return None
    try:
        return _open_dir(slug, root, create, "skill directory")
    finally:
        os.close(root)


def _publish(dir_fd: int, name: str, data: bytes) -> bool:
    """Atomically create dir_fd/name with data; False if name already exists."""
    tmp = f".tmp-{secrets.token_hex(16)}"
    fd = os.open(tmp, _TMP_FLAGS, 0o600, dir_fd=dir_fd)
    try:
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.link(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except FileExistsError:
            return False
        os.fsync(dir_fd)
        return True
    finally:
        try:
            os.unlink(tmp, dir_fd=dir_fd)
        except FileNotFoundError:
            pass


def snapshot(store: str, slug: str, source: str) -> str:
    """Store the exact bytes of source; return their SHA-256 hex digest."""
    _check_slug(slug)
    data = _read_input(source)
    digest = hashlib.sha256(data).hexdigest()
    skill_fd = _open_skill(store, slug, create=True)
    try:
        if not _publish(skill_fd, digest + ".md", data):
            _read_version(skill_fd, digest)
        return digest
    finally:
        os.close(skill_fd)


def list_versions(store: str, slug: str) -> list[tuple[str, int]]:
    """Return verified (digest, size) pairs sorted by digest."""
    skill_fd = _open_skill(store, slug, create=False)
    if skill_fd is None:
        return []
    try:
        versions = []
        for name in sorted(os.listdir(skill_fd)):
            match = _VERSION_FILE.fullmatch(name)
            if match:
                versions.append((match[1], len(_read_version(skill_fd, match[1]))))
        return versions
    finally:
        os.close(skill_fd)


def propose(store: str, slug: str, base: str, source: str) -> str:
    """Stage source as a candidate of archived version base; return its digest."""
    _check_slug(slug)
    _check_digest(base)
    data = _read_input(source)
    candidate = hashlib.sha256(data).hexdigest()
    skill_fd = _open_skill(store, slug, create=False)
    if skill_fd is None:
        raise StoreError("version not found")
    try:
        _read_known_version(skill_fd, base)
        if candidate == base:
            raise StoreError("candidate is identical to base version")
        # Reject a conflicting record before anything is written.
        candidates_fd = _open_dir(_CANDIDATES, skill_fd, False, "candidates directory")
        if candidates_fd is not None:
            try:
                _read_candidate(candidates_fd, base, candidate)
            finally:
                os.close(candidates_fd)
        if not _publish(skill_fd, candidate + ".md", data):
            _read_version(skill_fd, candidate)
        candidates_fd = _open_dir(_CANDIDATES, skill_fd, True, "candidates directory")
        try:
            name = f"{base}-{candidate}.json"
            if not _publish(candidates_fd, name, _candidate_record(base, candidate)):
                if not _read_candidate(candidates_fd, base, candidate):
                    raise StoreError(_CORRUPT_RECORD)
        finally:
            os.close(candidates_fd)
        return candidate
    finally:
        os.close(skill_fd)


def list_candidates(store: str, slug: str) -> list[tuple[str, str]]:
    """Return verified (base, candidate) pairs sorted by record name; read-only."""
    skill_fd = _open_skill(store, slug, create=False)
    if skill_fd is None:
        return []
    try:
        candidates_fd = _open_dir(_CANDIDATES, skill_fd, False, "candidates directory")
        if candidates_fd is None:
            return []
        try:
            pairs = []
            for name in sorted(os.listdir(candidates_fd)):
                if _TMP_FILE.fullmatch(name):
                    continue  # an in-flight publish, never a record
                match = _CANDIDATE_FILE.fullmatch(name)
                if not match or match[1] == match[2] or not _read_candidate(candidates_fd, match[1], match[2]):
                    raise StoreError(_CORRUPT_RECORD)
                _read_known_version(skill_fd, match[1])
                _read_known_version(skill_fd, match[2])
                pairs.append((match[1], match[2]))
            return pairs
        finally:
            os.close(candidates_fd)
    finally:
        os.close(skill_fd)


def export(store: str, slug: str, digest: str, out: str) -> None:
    """Write a stored version to a new path; never overwrite."""
    _check_digest(digest)
    skill_fd = _open_skill(store, slug, create=False)
    if skill_fd is None:
        raise StoreError("version not found")
    try:
        data = _read_version(skill_fd, digest)
    except FileNotFoundError:
        raise StoreError("version not found") from None
    finally:
        os.close(skill_fd)
    parent, name = os.path.split(out)
    if name in ("", ".", ".."):
        raise StoreError("invalid output path")
    parent_fd = _open_dir(parent.rstrip("/") or ("/" if parent else "."), None, False, "output directory")
    if parent_fd is None:
        raise StoreError("output directory not found")
    try:
        if not _publish(parent_fd, name, data):
            raise StoreError("output already exists")
    finally:
        os.close(parent_fd)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m commitverdict.skill_versions",
        description="Immutable content-addressed SKILL.md snapshots.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    shared = os.path.join(os.path.expanduser("~"), ".agents", "skills")
    for command in ("snapshot", "list", "export", "propose", "candidates"):
        sub = commands.add_parser(command)
        sub.add_argument("--store", default=os.path.join(shared, "archive"),
                         help="snapshot directory (default: ~/.agents/skills/archive)")
        sub.add_argument("--skill", required=True)
        if command == "snapshot":
            sub.add_argument("--file", help="source (default: ~/.agents/skills/<slug>/SKILL.md)")
        elif command == "export":
            sub.add_argument("--version", required=True)
            sub.add_argument("--out", required=True)
        elif command == "propose":
            sub.add_argument("--base", required=True)
            sub.add_argument("--file", required=True, help="candidate draft to stage")
    args = parser.parse_args(argv)
    try:
        if args.command == "snapshot":
            _check_slug(args.skill)
            source = args.file if args.file is not None else os.path.join(shared, args.skill, "SKILL.md")
            print(snapshot(args.store, args.skill, source))
        elif args.command == "list":
            for digest, size in list_versions(args.store, args.skill):
                print(f"{digest} {size}")
        elif args.command == "propose":
            print(propose(args.store, args.skill, args.base, args.file))
        elif args.command == "candidates":
            for base, candidate in list_candidates(args.store, args.skill):
                print(f"{base} {candidate} staged")
        else:
            export(args.store, args.skill, args.version, args.out)
    except StoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        code = errno.errorcode.get(exc.errno or 0, "unknown")
        print(f"error: filesystem error ({code})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
