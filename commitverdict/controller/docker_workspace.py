"""Private candidate snapshots for Docker workers; never expose a live Git worktree."""
import hashlib
import os
from pathlib import Path
import shutil
import stat
import time


class WorkspaceError(ValueError):
    pass


def copy_checkout(checkout, target):
    shutil.copytree(checkout, target, symlinks=True,
                    ignore=lambda _path, names: [n for n in names if n.lower() == ".git"])


def _checkpoint(deadline, cancelled):
    if cancelled is not None and cancelled():
        raise WorkspaceError("cancelled")
    if deadline is not None and time.time() >= deadline:
        raise WorkspaceError("timeout")


def _snapshot(root, *, original=False, deadline=None, cancelled=None):
    """Inspect only lstat-identified entries, without following guest symlinks."""
    result = {}
    pending = [root]
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                _checkpoint(deadline, cancelled)
                path = Path(entry.path)
                name = path.relative_to(root).as_posix()
                if entry.name.lower() == ".git":
                    if original:
                        continue
                    raise WorkspaceError("unsupported_file_type")
                mode = entry.stat(follow_symlinks=False).st_mode
                if stat.S_ISDIR(mode):
                    pending.append(path)
                elif stat.S_ISREG(mode):
                    digest = hashlib.sha256()
                    with path.open("rb") as source:
                        while chunk := source.read(1024 * 1024):
                            _checkpoint(deadline, cancelled)
                            digest.update(chunk)
                    result[name] = ("file", bool(mode & 0o111), digest.hexdigest())
                elif stat.S_ISLNK(mode):
                    result[name] = ("link", os.readlink(path))
                else:
                    raise WorkspaceError("unsupported_file_type")
    return result


def import_changes(checkout, candidate, allowed, *, deadline=None, cancelled=None):
    """Import only scoped, regular-file changes after the container is gone.

    Reject unexpected outputs rather than copy a guest directory or Git metadata
    wholesale. The controller's normal Git scope/commit verification still runs.
    """
    options = {"deadline": deadline, "cancelled": cancelled}
    before, after = _snapshot(checkout, original=True, **options), _snapshot(candidate, **options)
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    if changed.difference(allowed):
        raise WorkspaceError("scope_violation")
    for name in changed:
        dst, src = checkout / name, candidate / name
        for record in (before.get(name), after.get(name)):
            if record is not None and record[0] != "file":
                raise WorkspaceError("unsupported_file_type")
        if dst.parent.resolve() != dst.parent or src.parent.resolve() != src.parent:
            raise WorkspaceError("unsupported_file_type")
    for name in sorted(changed):
        _checkpoint(deadline, cancelled)
        dst, src = checkout / name, candidate / name
        if name not in after:
            dst.unlink()
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            with src.open("rb") as source, dst.open("wb") as target:
                while chunk := source.read(1024 * 1024):
                    _checkpoint(deadline, cancelled)
                    target.write(chunk)
            dst.chmod(0o755 if after[name][1] else 0o644)
