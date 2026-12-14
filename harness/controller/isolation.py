"""Opt-in Linux Bubblewrap confinement for job subprocesses. Never falls back to bare execution."""
from __future__ import annotations

import os
from pathlib import Path
import pwd
import stat
import subprocess
import sys

MODES = ("none", "bwrap", "docker")
# Only root-owned system installs are trusted; the parent PATH is never consulted.
BWRAP_PATHS = ("/usr/bin/bwrap", "/bin/bwrap")
WORK = "/work"
STEP = "/step"
# Narrow read-only system runtimes. /usr/local, /usr/share, /usr/src, /etc and /run stay hidden.
_SYSTEM = ("/usr/bin", "/usr/sbin", "/usr/lib", "/usr/lib32", "/usr/lib64", "/usr/libexec",
           "/bin", "/sbin", "/lib", "/lib32", "/lib64")
_LOADER = ("/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d")
# Never approved as runtimes: homes, temporary and runtime state, host configuration.
_PRIVATE = ("/home", "/root", "/tmp", "/var", "/run", "/proc", "/sys", "/dev", "/etc", "/mnt", "/media",
            "/private", "/Users")


class Unavailable(Exception):
    pass


def _check_runtime(path):
    p = Path(path) if isinstance(path, str) else None
    if (p is None or not p.is_absolute() or str(p) != path or ".." in p.parts or len(p.parts) < 3
            or any(path == root or path.startswith(root + "/") for root in _PRIVATE)):
        raise ValueError("runtimes must be approved absolute system directories")


def check_mode(mode, runtimes):
    if mode not in MODES:
        raise ValueError("invalid isolation mode")
    if not isinstance(runtimes, tuple) or (mode != "bwrap" and runtimes):
        raise ValueError("runtimes require bwrap isolation")
    for path in runtimes:
        _check_runtime(path)


def _overlap(a, b):
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def _system_dirs():
    return [path for path in _SYSTEM if os.path.isdir(path) and not os.path.islink(path)]


def mounts(runtimes, state_roots):
    """Resolve approved runtimes. Refuse any mount, built in or configured, that would expose
    the host home or contain (or sit inside) the repository, run or controller paths."""
    homes = {os.path.expanduser("~"), pwd.getpwuid(os.getuid()).pw_dir}
    hidden = {os.path.realpath(path) for path in (*map(str, state_roots), *homes)} - {"/"}
    resolved = []
    for path in runtimes:
        real = os.path.realpath(path)
        _check_runtime(real)
        if not os.path.isdir(real):
            raise ValueError("runtimes must be existing directories")
        resolved.append(real)
    for source in (*map(os.path.realpath, _system_dirs()), *resolved):
        if any(_overlap(source, root) for root in hidden):
            raise ValueError("sandbox mounts must not expose host home, repository or controller state")
    return tuple(resolved)


def _base():
    args = ["--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for path in _SYSTEM:
        if os.path.islink(path):
            args += ["--symlink", os.readlink(path), path]
        elif os.path.isdir(path):
            args += ["--ro-bind", path, path]
    for path in _LOADER:
        args += ["--ro-bind-try", path, path]
    return args


def locate(mode):
    if mode != "bwrap":
        raise ValueError("invalid isolation mode")
    if not sys.platform.startswith("linux"):
        raise Unavailable("unsupported_platform")
    for candidate in BWRAP_PATHS:
        try:
            info = os.stat(candidate)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022:
            break
    else:
        raise Unavailable("sandbox_missing")
    # Prove the namespaces (user, PID, network) can actually be created on this host.
    try:
        probe = subprocess.run([candidate, *_base(), "true"], env={"PATH": "/usr/bin:/bin"},
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        raise Unavailable("sandbox_unusable") from None
    if probe.returncode:
        raise Unavailable("sandbox_unusable")
    return candidate


def command(bwrap, runtimes, argv, worktree, private):
    """Wrap argv so it sees only its checkout, its step data and read-only runtimes."""
    args = [bwrap, *_base()]
    for path in runtimes:
        args += ["--ro-bind", path, path]
    args += ["--bind", str(worktree), WORK]
    git = Path(worktree) / ".git"
    if git.exists():
        # The link file stays read-only; the metadata it names is never mounted.
        args += ["--ro-bind", str(git), WORK + "/.git"]
    return [*args, "--bind", str(private), STEP, "--chdir", WORK, *argv]
