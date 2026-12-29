"""Operator-selected registered executor profiles, not model-controlled argv."""
import os
from pathlib import Path
import re
import sys

ADAPTERS = {"codex-cli": Path(__file__).resolve().with_name("codex_task.py"),
            "claude-cli": Path(__file__).resolve().with_name("external_task.py"),
            "opencode-cli": Path(__file__).resolve().with_name("external_task.py")}
KEYS = {"kind", "binary", "home", "model", "task", "allow_cloud_context"}
LOCAL_KEYS = KEYS | {"local_endpoint", "context_tokens", "output_tokens"}


def validate(spec):
    if not isinstance(spec, dict) or not isinstance(spec.get("kind"), str) or spec["kind"] not in ADAPTERS:
        raise ValueError("invalid_executor_profile")
    if spec.get("allow_cloud_context") is True:
        if set(spec) != KEYS:
            raise ValueError("invalid_executor_profile")
    elif spec.get("allow_cloud_context") is False and spec["kind"] == "opencode-cli":
        if set(spec) != LOCAL_KEYS:
            raise ValueError("invalid_executor_profile")
        endpoint = spec["local_endpoint"]
        match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1", endpoint) if isinstance(endpoint, str) else None
        if not match or int(match.group(1)) > 65535:
            raise ValueError("executor_local_endpoint_required")
        if (type(spec["context_tokens"]) is not int or type(spec["output_tokens"]) is not int
                or not 0 < spec["output_tokens"] < spec["context_tokens"] <= 1048576):
            raise ValueError("executor_local_limits_required")
        if not isinstance(spec["model"], str) or not re.fullmatch(r"omlx/[a-zA-Z0-9_.:-]+", spec["model"]):
            raise ValueError("executor_local_model_required")
    else:
        raise ValueError("invalid_executor_profile")
    for key in ("binary", "home", "model", "task"):
        if not isinstance(spec[key], str) or not spec[key].strip() or "\x00" in spec[key]:
            raise ValueError("invalid_executor_profile")
    binary, home = Path(spec["binary"]), Path(spec["home"])
    if not binary.is_absolute() or not home.is_absolute():
        raise ValueError("executor_paths_must_be_absolute")
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise ValueError("executor_binary_unavailable")
    if not home.is_dir() or home.is_symlink() or home.stat().st_uid != os.getuid() or home.stat().st_mode & 0o077:
        raise ValueError("executor_home_must_be_private")
    if not re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,128}", spec["model"]) or len(spec["task"].encode()) > 32768:
        raise ValueError("invalid_executor_profile")
    return spec


def route(spec, snapshot):
    checked = validate(spec)
    return {"name": checked["kind"] + "-direct",
            "argv": [sys.executable, "-I", str(ADAPTERS[checked["kind"]]), str(snapshot)]}


def normalize_job(data, placeholder):
    """Accept exactly one executor selection or preserve the old raw command profiles."""
    if "executor" not in data:
        return data
    if ("routes" in data or "native_baseline_task" in data or "native_baseline_attempts" in data
            or "native_proposal_only" in data or "native_block_mcp" in data
            or "workflow_risk" in data or "native_workflow_tools" in data or "worktree_binding" in data
            or data.get("allow_native_engineering") is True
            or data.get("isolation", "none") != "none" or data.get("max_attempts") != 1):
        raise ValueError("executor_registered_direct_only")
    validate(data["executor"])
    return {**data, "routes": [route(data["executor"], placeholder)]}
