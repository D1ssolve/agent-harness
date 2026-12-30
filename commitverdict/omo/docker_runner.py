"""Opt-in Docker transport for a disposable session with a persistent workspace."""
import argparse
from dataclasses import dataclass
import json
import fcntl
import hashlib
import os
from pathlib import Path
import re
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from uuid import UUID

IMAGE = re.compile(r"sha256:[a-f0-9]{64}")
CID = re.compile(r"[a-f0-9]{64}")
CONTEXT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
ENV = ("HOME", "PATH")
MAX_OUTPUT = 64 * 1024


class RunnerError(RuntimeError):
    """Diagnostics must not contain Docker output, paths or session content."""


def _directory(path):
    if (not path.is_absolute() or path.resolve() != path or not path.is_dir()
            or any(mark in str(path) for mark in (",", "\n", "\r", '"'))):
        raise RunnerError("invalid_session_directory")
    return path


def _mount(root, name, target, *, readonly=False):
    path = _directory(root / name)
    value = f"type=bind,src={path},dst={target}"
    return value + (",readonly" if readonly else "")


def _env():
    result = {k: os.environ[k] for k in ENV if k in os.environ}
    # Docker should not look for a default context via arbitrary environment variables.
    result["PATH"] = result.get("PATH", os.defpath)
    return result


def _command(argv, env, stage, *, timeout=10):
    try:
        result = subprocess.run(argv, env=env, text=True, capture_output=True, timeout=timeout,
                                stdin=subprocess.DEVNULL, check=False)
    except subprocess.TimeoutExpired:
        raise RunnerError(stage + "_timeout") from None
    except OSError:
        raise RunnerError(stage + "_unavailable") from None
    if result.returncode:
        raise RunnerError(stage + "_failed")
    return result.stdout.strip()


@dataclass(frozen=True)
class ContainerResult:
    exit_code: int
    stdout: str


def _attach(argv, env, timeout, *, cancelled=None, capture_exit=False):
    """Bound caller memory as well as time. Docker stderr never reaches a receipt."""
    deadline = time.monotonic() + timeout
    try:
        child = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        raise RunnerError("docker_session_unavailable") from None
    output = bytearray()
    try:
        descriptor = child.stdout.fileno()
        while True:
            remaining = deadline - time.monotonic()
            if cancelled is not None and cancelled():
                raise RunnerError("docker_session_cancelled")
            if remaining <= 0:
                raise RunnerError("docker_session_timeout")
            if not select.select([descriptor], [], [], min(remaining, 0.1) if cancelled is not None else remaining)[0]:
                continue
            chunk = os.read(descriptor, min(8192, MAX_OUTPUT + 1 - len(output)))
            if not chunk:
                break
            output.extend(chunk)
            if len(output) > MAX_OUTPUT:
                raise RunnerError("docker_session_output_limit")
        try:
            exit_code = child.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise RunnerError("docker_session_timeout") from None
        if exit_code and not capture_exit:
            raise RunnerError("docker_session_failed")
        try:
            decoded = output.decode("utf-8").strip()
            return ContainerResult(exit_code, decoded) if capture_exit else decoded
        except UnicodeDecodeError:
            raise RunnerError("invalid_session_output") from None
    finally:
        child.stdout.close()
        if child.poll() is None:
            child.kill()
            child.wait()


def _endpoint(binary, context, env):
    if not isinstance(context, str) or not CONTEXT.fullmatch(context):
        raise RunnerError("invalid_docker_context")
    url = _command([binary, "context", "inspect", context, "--format",
                    "{{.Endpoints.docker.Host}}"], env, "docker_context")
    parsed = urlsplit(url)
    if (parsed.scheme != "unix" or parsed.netloc or parsed.query or parsed.fragment
            or not parsed.path.startswith("/") or any(c.isspace() for c in url)):
        raise RunnerError("local_docker_required")
    return url


# Only controller-generated values may cross into a managed worker. The image
# owns PATH and its toolchain; no caller environment or arbitrary runtime mounts.
_STEP_ENV = frozenset({"HOME", "TMPDIR", "LANG", "GIT_CONFIG_NOSYSTEM",
    "GIT_TERMINAL_PROMPT", "GIT_CONFIG_GLOBAL", "GIT_LITERAL_PATHSPECS",
    "COMMITVERDICT_ATTEMPT", "COMMITVERDICT_FEEDBACK", "COMMITVERDICT_STEP_DEADLINE",
    "COMMITVERDICT_ROLE", "COMMITVERDICT_BASE", "COMMITVERDICT_ROUTE",
    "COMMITVERDICT_COUNTEREXAMPLES", "COMMITVERDICT_CHECK_FEEDBACK",
    "COMMITVERDICT_GATE_RESULTS", "COMMITVERDICT_METRICS_FILE"})

def _step_options(env):
    if (not isinstance(env, dict) or set(env) - _STEP_ENV
            or any(not isinstance(value, str) or "\x00" in value or len(value.encode()) > 65536
                   for value in env.values())
            or sum(len(v.encode()) for v in env.values()) > 131072
            or env.get("HOME") != "/step/home" or env.get("TMPDIR") != "/tmp"
            or env.get("COMMITVERDICT_ROLE") not in ("executor", "gate", "review")):
        raise RunnerError("invalid_step_environment")
    if os.getuid() == 0:
        raise RunnerError("nonroot_step_owner_required")
    return [option for name, value in sorted(env.items()) for option in ("--env", f"{name}={value}")]


def step_label(root):
    return "org.commitverdict.step=" + hashlib.sha256(os.fsencode(root)).hexdigest()


def _plan(root, image_id, argv, *, readonly_work=False, exec_tmpfs_mib=None, step_env=None):
    if not isinstance(image_id, str) or not IMAGE.fullmatch(image_id):
        raise RunnerError("immutable_image_id_required")
    if not argv or not all(isinstance(a, str) and a and "\x00" not in a for a in argv):
        raise RunnerError("invalid_runner_command")
    tmpfs = "--tmpfs=/tmp:rw,nosuid,nodev,size=32m"
    if exec_tmpfs_mib is not None:
        if (not readonly_work and step_env is None) or type(exec_tmpfs_mib) is not int or not 64 <= exec_tmpfs_mib <= 768:
            raise RunnerError("invalid_executable_tmpfs")
        # Explicit operator opt-in for native compiler/test binaries. No executable host mount.
        tmpfs = f"--tmpfs=/tmp:rw,exec,nosuid,nodev,size={exec_tmpfs_mib}m,mode=1777"
    mounts = ["--mount", _mount(root, "work", "/work", readonly=readonly_work)]
    user, step_options = "1000:1000", []
    if step_env is not None:
        step_options = ["--label", step_label(root), *_step_options(step_env)]
        if readonly_work != (step_env["COMMITVERDICT_ROLE"] != "executor"):
            raise RunnerError("invalid_step_workspace_mode")
        user = f"{os.getuid()}:{os.getgid()}"
        mounts = ["--mount", _mount(root, "step", "/step"), *mounts]
    elif not readonly_work:
        mounts = ["--mount", _mount(root, "runtime", "/stage", readonly=True),
                  "--mount", _mount(root, "state", "/state"), *mounts]
    return [
        "create", "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true", "--pids-limit=80", "--memory=1536m", "--cpus=2",
        f"--user={user}", tmpfs, "--workdir=/work", *step_options,
        *([] if exec_tmpfs_mib is None else ["--env", "GOCACHE=/tmp/go-build", "--env", "GOTMPDIR=/tmp"]),
        *mounts,
        "--entrypoint", argv[0], image_id, *argv[1:],
    ]



def check_available(context, image_id):
    """Only inspect a local, already-present Linux image. Never pull at run time."""
    if not isinstance(image_id, str) or not IMAGE.fullmatch(image_id):
        raise RunnerError("immutable_image_id_required")
    binary = shutil.which("docker")
    if not binary:
        raise RunnerError("docker_unavailable")
    env = _env()
    endpoint = _endpoint(binary, context, env)
    with tempfile.TemporaryDirectory(prefix="commitverdict-docker-config-") as config:
        result = _command([binary, "--config", config, "--host", endpoint, "image", "inspect",
                           "--format", "{{.Os}} {{.Id}}", image_id], env, "docker_image")
    if result != "linux " + image_id:
        raise RunnerError("docker_linux_image_required")

def _confirmed_exit(client, identity, env, attached):
    """An attach failure is not evidence that the guest command actually exited."""
    raw = _command([*client, "container", "inspect", "--format", "{{json .State}}", identity],
                   env, "docker_state")
    try:
        state = json.loads(raw)
        code = state["ExitCode"]
        if (state["Status"] != "exited" or state["Error"] or state["OOMKilled"] is not False
                or type(code) is not int or not 0 <= code < 125 or code != attached.exit_code):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise RunnerError("docker_session_unconfirmed") from None
    return attached


def execute(root, *, context, image_id, argv, timeout=45, readonly_work=False, cancelled=None,
            exec_tmpfs_mib=None, capture_result=False, step_env=None):
    """Run a trusted container command. Keep only the session's owned directories."""
    root = _directory(Path(root))
    info = root.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise RunnerError("private_session_root_required")
    if type(timeout) is not int or not 1 <= timeout <= 90:
        raise RunnerError("invalid_session_deadline")
    if capture_result and not readonly_work and step_env is None:
        raise RunnerError("invalid_verifier_result_mode")
    command = _plan(root, image_id, argv, readonly_work=readonly_work, exec_tmpfs_mib=exec_tmpfs_mib, step_env=step_env)
    binary = shutil.which("docker")
    if not binary:
        raise RunnerError("docker_unavailable")
    env = _env()
    endpoint = _endpoint(binary, context, env)
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    # Hold one writer for both workspace and session summary. No other path may be mounted.
    with os.fdopen(os.open(root / ".runner.lock", flags, 0o600), "w") as lock:
        st = os.fstat(lock.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise RunnerError("invalid_session_lock")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunnerError("session_busy") from None
        # Empty Docker config prevents implicit proxy settings/credentials entering the guest.
        with tempfile.TemporaryDirectory(dir=root, prefix=".docker-config-") as config:
            client = [binary, "--config", config, "--host", endpoint]
            identity = _command([*client, *command], env, "docker_create", timeout=20)
            if not CID.fullmatch(identity):
                raise RunnerError("container_identity_unavailable")
            try:
                if cancelled is not None and cancelled():
                    raise RunnerError("docker_session_cancelled")
                output = _attach([*client, "start", "--attach", identity], env, timeout, cancelled=cancelled,
                                 **({"capture_exit": True} if capture_result else {}))
                if capture_result:
                    output = _confirmed_exit(client, identity, env, output)
            except BaseException:
                try:
                    _command([*client, "rm", "--force", "--volumes", identity], env, "docker_cleanup")
                except RunnerError:
                    raise RunnerError("docker_cleanup_failed") from None
                raise
            _command([*client, "rm", "--force", "--volumes", identity], env, "docker_cleanup")
            return output



def supervised(root, *, lock_fd, markers, **options):
    """Keep the controller flock inherited by the bounded Docker supervisor.
    If the controller exits, the supervisor still stops/removes its container.
    """
    request = {"root": str(root), "markers": list(map(str, markers)), "options": options}
    try:
        result = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), "_supervise_step"],
                                input=json.dumps(request), text=True, capture_output=True,
                                pass_fds=(lock_fd,), check=False)
        if result.returncode != 0:
            raise RunnerError("docker_supervisor_failed")
        value = json.loads(result.stdout)
        if "error" in value:
            code = value["error"]
            if not isinstance(code, str) or not re.fullmatch(r"[a-z_]{1,80}", code):
                raise RunnerError("docker_supervisor_failed")
            raise RunnerError(code)
        if type(value["exit_code"]) is not int or not isinstance(value["stdout"], str):
            raise RunnerError("docker_supervisor_failed")
        return ContainerResult(value["exit_code"], value["stdout"])
    except (OSError, ValueError, KeyError, TypeError):
        raise RunnerError("docker_supervisor_failed") from None


def _supervise_step():
    request = json.load(sys.stdin)
    markers = [Path(marker) for marker in request["markers"]]
    try:
        value = execute(Path(request["root"]), **request["options"],
                        cancelled=lambda: any(marker.exists() for marker in markers),
                        capture_result=True)
        print(json.dumps({"exit_code": value.exit_code, "stdout": value.stdout}))
    except RunnerError as exc:
        print(json.dumps({"error": str(exc)}))


def main():
    """Fixture-only CLI for the separately staged native OmO proof."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--context", required=True)
    parser.add_argument("--image-id", required=True)
    parser.add_argument("phase", choices=("create", "resume"))
    parser.add_argument("session")
    args = parser.parse_args()
    try:
        if str(UUID(args.session)) != args.session:
            raise ValueError
    except ValueError:
        parser.error("canonical session ID required")
    try:
        result = execute(args.root, context=args.context, image_id=args.image_id,
                         argv=("node", "/stage/probe.mjs", args.phase, args.session))
    except RunnerError as exc:
        parser.exit(2, f"{exc}\n")
    print(result)


if __name__ == "__main__":
    if sys.argv[1:] == ["_supervise_step"]:
        _supervise_step()
    else:
        main()
