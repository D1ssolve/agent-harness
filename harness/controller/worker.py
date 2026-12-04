"""Model-backed executor/reviewer for a single operator-selected text file."""
import ipaddress
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from harness.omo.native import Native, NativeError


def route(config):
    model = config["model"]
    url = urlsplit(model["url"])
    if url.username or url.password or url.query or url.fragment or not url.hostname:
        raise ValueError("invalid endpoint")
    try:
        ip = ipaddress.ip_address(url.hostname)
        local = ip.is_loopback or any(ip in network for network in
            map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
    except ValueError:
        local = url.hostname == "localhost"
    if url.scheme != "https" and not (url.scheme == "http" and local and not model.get("key_file")):
        raise ValueError("HTTPS required for this endpoint")
    if not local and config.get("allow_external_transfer") is not True:
        raise ValueError("external route requires explicit authorization")
    if "cost" in model:
        import math
        rates = model["cost"]
        if set(rates) != {"input", "output", "cacheRead", "cacheWrite"} or not all(
            type(r) in (int, float) and math.isfinite(r) and r >= 0 for r in rates.values()
        ):
            raise ValueError("invalid model pricing")
    return model


def target(name):
    p = Path(name)
    root = Path.cwd()
    file = root / p
    if (not p.parts or p.is_absolute() or ".." in p.parts or ".git" in name.lower().split("/")
            or file.resolve(strict=True) != file or not stat.S_ISREG(file.stat().st_mode)
            or file.stat().st_size > 64000):
        raise ValueError("invalid input file")
    return file


def perform(config):
    model = route(config)
    file = target(config["file"])
    review = os.environ["HARNESS_ROLE"] == "review"
    instruction = ('Return only JSON {"approved":true} or {"approved":false}. Judge correctness independently.'
                   if review else 'Return only JSON with a single "content" field containing the complete replacement file.')
    brief = json.dumps({"task": config["task"], "filename": config["file"], "content": file.read_text(),
                        "previous_check": os.environ.get("HARNESS_FEEDBACK", ""), "response": instruction})
    with tempfile.TemporaryDirectory() as tmp, Native(Path(tmp), model=model,
            binary=config["omo"], seconds=config.get("timeout", 60)) as rpc:
        try:
            answer = rpc.prompt(brief)
        finally:
            metrics = os.environ.get("HARNESS_METRICS_FILE")
            if metrics:
                try:
                    stats = rpc.command("get_session_stats")
                    cost = stats.get("cost") if "cost" in model else None
                    Path(metrics).write_text(json.dumps({"tokens": stats.get("tokens"), "cost": cost}))
                except (NativeError, OSError):
                    pass
    result = json.loads(answer)
    if not isinstance(result, dict):
        raise ValueError("invalid response object")
    if review:
        return 0 if result == {"approved": True} and result["approved"] is True else 1
    content = result["content"]
    if not isinstance(content, str) or len(content.encode()) > 128000:
        raise ValueError("invalid candidate")
    file.write_text(content)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(perform(json.loads(Path(sys.argv[1]).read_text())))
    except NativeError as error:
        # Stable process exit codes survive the controller's output redaction.
        codes = {"rpc_deadline": 20, "rpc_eof": 21, "turn_failed": 22,
                 "invalid_permission_preset": 23, "unexpected_project_trust": 23,
                 "model_mismatch": 24, "unsupported_rpc": 25, "empty_answer": 26}
        sys.exit(codes.get(str(error), 27))
    except (KeyError, ValueError, TypeError):
        sys.exit(28)
    except OSError:
        sys.exit(29)
