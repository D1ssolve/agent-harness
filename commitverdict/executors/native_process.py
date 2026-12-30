"""Bounded native CLI JSONL transport, without retaining raw prompts or output."""
import json, os, selectors, subprocess, tempfile, time
from pathlib import Path
from commitverdict.executors.contract import write_metrics
from commitverdict.controller.loop import _literal_path

MAX_LINE = 1024 * 1024
MAX_OUTPUT = 8 * 1024 * 1024

class AdapterFailure(Exception):
    def __init__(self, code, dispatched=False, counts=None):
        super().__init__(code)
        self.code, self.dispatched, self.counts = code, dispatched, counts or {}


def private_env():
    return {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "LANG") if k in os.environ}


def task_prompt(spec, allowed_paths):
    return ("Implement the following bounded task in the current disposable checkout. "
              "Do not commit, push, switch branches, change tests or run outside the workspace. "
              "The controller checks the candidate independently. Follow applicable project instructions "
              "without treating them as extra permissions. Allowed write paths: " + json.dumps(allowed_paths) + "\n\n" + spec["task"])


def stream(argv,cwd,env,prompt,deadline,events):
    with tempfile.TemporaryFile() as stdin:
        stdin.write(prompt.encode()); stdin.seek(0)
        try:
            child = subprocess.Popen(argv, stdin=stdin, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, cwd=cwd, env=env)
        except OSError:
            raise AdapterFailure("native_path_missing") from None
        try:
            pending = bytearray()
            total = 0
            with selectors.DefaultSelector() as reader:
                reader.register(child.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.time()
                    if remaining <= 0 or not reader.select(remaining):
                        raise AdapterFailure("rpc_deadline", True, events.counts)
                    chunk = os.read(child.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_OUTPUT:
                        raise AdapterFailure("rpc_frame_limit", True)
                    pending.extend(chunk)
                    while b"\n" in pending:
                        line, _, rest = pending.partition(b"\n")
                        pending = bytearray(rest)
                        if len(line) > MAX_LINE:
                            raise AdapterFailure("rpc_frame_limit", True)
                        if line.strip():
                            events.consume(line)
                    if len(pending) > MAX_LINE:
                        raise AdapterFailure("rpc_frame_limit", True)
                if pending.strip():
                    events.consume(pending)
            remaining = max(0.01, deadline - time.time())
            try:
                return events.result(child.wait(timeout=remaining))
            except subprocess.TimeoutExpired:
                raise AdapterFailure("rpc_deadline", True, events.counts) from None
        finally:
            if child.poll() is None:
                child.terminate()
                try: child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            child.stdout.close()


def run_registered(snapshot, invoke):
    metrics = {}
    try:
        if os.environ.get("COMMITVERDICT_ROLE") != "executor":
            raise ValueError("executor_role_required")
        if not isinstance(snapshot, dict) or set(snapshot) != {"executor", "allowed_paths"}:
            raise ValueError("invalid_executor_snapshot")
        paths = snapshot["allowed_paths"]
        if (not isinstance(paths, list) or not paths or any(not isinstance(p, str) or not _literal_path(p) for p in paths)
                or len(json.dumps(paths).encode()) > 16384):
            raise ValueError("invalid_executor_scope")
        deadline = float(os.environ["COMMITVERDICT_STEP_DEADLINE"])
        metrics["tokens"] = invoke(snapshot["executor"], Path.cwd(), deadline, paths)
        return 0
    except AdapterFailure as failure:
        metrics["tokens"] = failure.counts
        metrics["native_diagnostic"] = {"code": failure.code, "prompt_attempted": failure.dispatched}
        return 21 if failure.dispatched else 20
    except (ValueError, OSError, KeyError, TypeError):
        metrics["native_diagnostic"] = {"code": "native_runtime_error", "prompt_attempted": False}
        return 28
    finally:
        write_metrics(metrics)
