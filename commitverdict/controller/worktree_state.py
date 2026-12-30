"""Read-only verification fingerprint of Git-visible state in a working copy."""
import errno
import hashlib
import os
import stat
import time

from commitverdict.controller import loop


_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _digest_path(root, name, deadline):
    parts = name.split(b"/")
    if any(part in (b"", b".", b"..", b".git") for part in parts):
        raise ValueError("unsupported_worktree_entry")
    directory = os.open(root, _DIRECTORY)
    try:
        for part in parts[:-1]:
            child = os.open(part, _DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        entry = parts[-1]
        before = os.stat(entry, dir_fd=directory, follow_symlinks=False)
        if stat.S_ISLNK(before.st_mode):
            return b"link:" + hashlib.sha256(os.readlink(entry, dir_fd=directory)).digest()
        if stat.S_ISDIR(before.st_mode):
            return b"directory"  # An indexed file was replaced by a directory.
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("unsupported_worktree_entry")
        fd = os.open(entry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            def identity(info):
                return (info.st_mode, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            expected = identity(before)
            if identity(os.fstat(stream.fileno())) != expected:
                raise ValueError("worktree_changed_during_checks")
            digest = hashlib.sha256()
            while chunk := stream.read(1024 * 1024):
                if time.time() >= deadline:
                    raise loop.BudgetExpired
                digest.update(chunk)
            if identity(os.fstat(stream.fileno())) != expected:
                raise ValueError("worktree_changed_during_checks")
        return b"file:" + str(before.st_mode & 0o777).encode() + b":" + digest.digest()
    except (FileNotFoundError, NotADirectoryError):
        return b"missing"
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise ValueError("worktree_changed_during_checks") from None
        raise
    finally:
        os.close(directory)


def fingerprint(work, tree, deadline):
    """Include HEAD, staged entries, tracked paths, and unignored untracked paths."""
    head = loop._git(work, tree, "rev-parse", "--verify", "HEAD")
    index = loop._git(work, tree, "ls-files", "--stage", "-z")
    if any(entry.startswith(b"160000 ") for entry in index.split(b"\0")):
        raise ValueError("unsupported_worktree_submodule")
    paths = loop._git(work, tree, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    digest = hashlib.sha256(b"worktree-fingerprint-v1\0")

    def add(value):
        digest.update(len(value).to_bytes(8, "big"))
        digest.update(value)

    add(head)
    add(index)
    for name in sorted(set(paths.split(b"\0")) - {b""}):
        if time.time() >= deadline:
            raise loop.BudgetExpired
        add(name)
        add(_digest_path(tree, name, deadline))
    return digest.hexdigest()
