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

CANDIDATE_LIMIT = 128000
# Worst-case JSON escaping (\u00XX per byte) of a full-size candidate plus envelope slack.
ANSWER_LIMIT = 6 * CANDIDATE_LIMIT + 4096
BAD_JSON, BAD_SHAPE = 30, 31


class InvalidAnswer(Exception):
    """Rejected model answer. Carries only a stable exit code, never model text."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _decode(answer, fenced):
    """Decode exactly one strict JSON value, optionally wrapped in one whole ```json block."""
    if len(answer) > ANSWER_LIMIT:
        raise InvalidAnswer(BAD_JSON)
    if fenced:
        lines = answer.strip().split("\n")
        if lines[0].rstrip() == "```json":
            if len(lines) < 3 or lines[-1].rstrip() != "```":
                raise InvalidAnswer(BAD_JSON)
            answer = "\n".join(lines[1:-1])

    def unique(pairs):
        if len({key for key, _ in pairs}) != len(pairs):
            raise InvalidAnswer(BAD_JSON)
        return dict(pairs)

    def constant(_):
        raise InvalidAnswer(BAD_JSON)

    try:
        return json.loads(answer, object_pairs_hook=unique, parse_constant=constant)
    except (ValueError, RecursionError):
        raise InvalidAnswer(BAD_JSON) from None


def parse_review(answer):
    """Bare JSON {"approved": true|false} only; returns the boolean verdict."""
    result = _decode(answer, fenced=False)
    if type(result) is not dict or set(result) != {"approved"} or type(result["approved"]) is not bool:
        raise InvalidAnswer(BAD_SHAPE)
    return result["approved"]


def parse_candidate(answer):
    """Exactly {"content": str}; returns the UTF-8 bytes to write."""
    result = _decode(answer, fenced=True)
    if type(result) is not dict or set(result) != {"content"} or type(result["content"]) is not str:
        raise InvalidAnswer(BAD_SHAPE)
    try:
        data = result["content"].encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidAnswer(BAD_SHAPE) from None
    if len(data) > CANDIDATE_LIMIT:
        raise InvalidAnswer(BAD_SHAPE)
    return data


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
    if review:
        return 0 if parse_review(answer) else 1
    file.write_bytes(parse_candidate(answer))
    return 0


def main(config_path):
    # Stable process exit codes survive the controller's output redaction; nothing is printed.
    try:
        return perform(json.loads(Path(config_path).read_text()))
    except NativeError as error:
        codes = {"rpc_deadline": 20, "rpc_eof": 21, "turn_failed": 22,
                 "invalid_permission_preset": 23, "unexpected_project_trust": 23,
                 "model_mismatch": 24, "unsupported_rpc": 25, "empty_answer": 26}
        return codes.get(str(error), 27)
    except InvalidAnswer as error:
        return error.code
    except (KeyError, ValueError, TypeError):
        return 28
    except OSError:
        return 29


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
