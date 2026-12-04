"""Bind a Hermes CLI session to the Git checkout it runs in, after the user's consent."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], env={"PATH": os.defpath, "GIT_OPTIONAL_LOCKS": "0"},
                                   stderr=subprocess.DEVNULL, text=True, timeout=5).strip()


def binding(root):
    root = Path(root)
    dotgit = root / ".git"
    if not root.is_absolute() or root.resolve() != root or dotgit.is_symlink() or not dotgit.exists():
        raise ValueError("invalid_worktree")
    try:
        admin = Path(git(root, "rev-parse", "--absolute-git-dir")).resolve()
        if dotgit.is_file():
            # Linked worktree: its admin directory must point back at this checkout.
            owned = (admin / Path((admin / "gitdir").read_text().strip())).resolve() == dotgit
        else:
            owned = dotgit.is_dir() and admin == dotgit
        if not owned or Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root:
            raise ValueError("invalid_worktree")
        branch = git(root, "rev-parse", "--abbrev-ref", "HEAD")
        info = root.stat()
        return dict(root=str(root), branch=branch, gitdir=str(admin), device=info.st_dev, inode=info.st_ino)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("invalid_worktree") from exc


def select_workspace(cwd):
    """The enclosing repository root, or None outside git and in unsupported layouts such as submodules."""
    try:
        return binding(Path(git(Path(cwd).resolve(), "rev-parse", "--show-toplevel")).resolve())
    except (ValueError, OSError, subprocess.SubprocessError):
        return None


def scope_dir(control, root):
    # The "wtui" directory name predates generic binding; renaming it would drop existing consents.
    return Path(control) / "wtui" / hashlib.sha256(os.fsencode(root)).hexdigest()


def authorized(control, selected):
    try:
        saved = json.loads((scope_dir(control, selected["root"]) / "scope.json").read_text())
        return saved == selected
    except FileNotFoundError:
        return False


def authorize(control, selected, filename="scope.json", data=None):
    scope = scope_dir(control, selected["root"])
    scope.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=scope, delete=False) as file:
        json.dump(selected if data is None else data, file)
    os.replace(file.name, scope / filename)


def session_binding(control, cwd):
    # Hermes provides the session cwd to each MCP connection, including in a shared gateway.
    # Without consent the session keeps the registered projects.
    selected = select_workspace(cwd)
    return selected if selected and authorized(control, selected) else None
