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
from commitverdict import verification
from commitverdict.omo.native import Native, NativeError
from commitverdict.controller import local_response

CANDIDATE_LIMIT = 128000
# Worst-case JSON escaping (\u00XX per byte) of a full-size candidate plus envelope slack.
ANSWER_LIMIT = 6 * CANDIDATE_LIMIT + 4096
BAD_JSON, BAD_SHAPE = 30, 31
# Exact replacement: old text absent or ambiguous; target drifted or moved during the model call.
NO_MATCH, STALE_TARGET = 32, 33
EXACT_REPLACE = "exact_replace"


class InvalidAnswer(Exception):
    """Rejected model answer or stale target. Carries only a stable exit code, never model text or paths."""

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


def locate(original, old):
    """Offset of the single literal byte occurrence of old in original."""
    # The second search starts one byte later so overlapping repeats count as ambiguous.
    start = original.find(old)
    if start < 0 or original.find(old, start + 1) >= 0:
        raise InvalidAnswer(NO_MATCH)
    return start


def parse_exact(answer, original, anchor=None, *, fenced=True):
    """Exactly {"old": str, "new": str}, or {"new": str} when a trusted anchor supplies old;
    returns `original` bytes with the single occurrence of old replaced."""
    result = _decode(answer, fenced=fenced)
    fields = {"new"} if anchor else {"old", "new"}
    if type(result) is not dict or set(result) != fields or any(type(result[key]) is not str for key in fields):
        raise InvalidAnswer(BAD_SHAPE)
    try:
        old = anchor or result["old"].encode("utf-8")
        new = result["new"].encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidAnswer(BAD_SHAPE) from None
    if not old or old == new:
        raise InvalidAnswer(BAD_SHAPE)
    start = locate(original, old)
    data = original[:start] + new + original[start + len(old):]
    if len(data) > CANDIDATE_LIMIT:
        raise InvalidAnswer(BAD_SHAPE)
    return data


def exact_mode(config):
    """Trusted route opt-in; an absent edit_mode keeps the legacy whole-file contract."""
    if "edit_mode" not in config:
        return False
    if config["edit_mode"] != EXACT_REPLACE:
        raise ValueError("unsupported edit mode")
    return True


def edit_anchor(config):
    """Trusted operator-selected fragment as UTF-8 bytes; exact mode on a loopback model route only."""
    if "edit_anchor" not in config:
        return None
    if config.get("edit_mode") != EXACT_REPLACE:
        raise ValueError("edit_anchor requires exact replacement")
    host = urlsplit(config["model"]["url"]).hostname
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if not loopback:
        raise ValueError("edit_anchor requires a loopback model route")
    anchor = config["edit_anchor"]
    try:
        data = anchor.encode("utf-8") if type(anchor) is str else b""
    except UnicodeEncodeError:
        data = b""
    if not data or len(data) > CANDIDATE_LIMIT:
        raise ValueError("invalid edit_anchor")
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


def write_if_unchanged(name, file, identity, original, data):
    """Write through the revalidated target only if it is the same file still holding the snapshot bytes."""
    try:
        current = target(name)
        stream = current.open("r+b")
    except (ValueError, FileNotFoundError):
        raise InvalidAnswer(STALE_TARGET) from None
    with stream:
        status = os.fstat(stream.fileno())
        if (current != file or (status.st_dev, status.st_ino) != identity
                or stream.read(len(original) + 1) != original):
            raise InvalidAnswer(STALE_TARGET)
        stream.seek(0)
        stream.write(data)
        stream.truncate()


def perform(config):
    review = os.environ["COMMITVERDICT_ROLE"] == "review"
    local_address = local_response.endpoint(config, review=review)
    model = config["model"] if local_address else route(config)
    exact = exact_mode(config) and not review
    anchor = edit_anchor(config)
    file = target(config["file"])
    if exact:
        # Snapshot before the model runs; the edit applies to these exact bytes, line endings included.
        with file.open("rb") as stream:
            status = os.fstat(stream.fileno())
            original = stream.read()
        identity = (status.st_dev, status.st_ino)
        content = original.decode("utf-8")
        if anchor:
            # The selection must be unambiguous in the snapshot before any model is contacted.
            locate(original, anchor)
            instruction = ('Return only JSON {"new": string}. "new" replaces selected_fragment, the exact text '
                           'selected from content; everything outside it stays unchanged.')
        else:
            instruction = ('Return only JSON {"old": string, "new": string}. "old" must be copied exactly from content, '
                           'including whitespace and line endings, and occur exactly once; "new" replaces it.')
    else:
        content = file.read_text()
        instruction = ('Return only JSON {"approved":true} or {"approved":false}. Judge correctness independently.'
                       if review else 'Return only JSON with a single "content" field containing the complete replacement file.')
    fields = {"task": config["task"], "filename": config["file"], "content": content,
              "previous_check": os.environ.get("COMMITVERDICT_FEEDBACK", ""), "response": instruction}
    if exact and anchor:
        fields["selected_fragment"] = config["edit_anchor"]
    if not review and (examples := verification.feedback()):
        fields["counterexamples"] = examples
    brief = json.dumps(fields)
    if local_address:
        tokens = {}
        try:
            answer = local_response.complete(model, local_address, brief, tokens)
        finally:
            metrics = os.environ.get("COMMITVERDICT_METRICS_FILE")
            if tokens and metrics:
                try:
                    Path(metrics).write_text(json.dumps({"tokens": tokens, "cost": None}))
                except OSError:
                    pass
        data = parse_exact(answer, original, anchor, fenced=False)
        write_if_unchanged(config["file"], file, identity, original, data)
        return 0
    with tempfile.TemporaryDirectory() as tmp, Native(Path(tmp), model=model,
            binary=config["omo"], seconds=config.get("timeout", 60)) as rpc:
        try:
            answer = rpc.prompt(brief)
        finally:
            metrics = os.environ.get("COMMITVERDICT_METRICS_FILE")
            if metrics:
                try:
                    stats = rpc.command("get_session_stats")
                    cost = stats.get("cost") if "cost" in model else None
                    Path(metrics).write_text(json.dumps({"tokens": stats.get("tokens"), "cost": cost}))
                except (NativeError, OSError):
                    pass
    if review:
        return 0 if parse_review(answer) else 1
    if exact:
        write_if_unchanged(config["file"], file, identity, original, parse_exact(answer, original, anchor))
        return 0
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
    except (InvalidAnswer, local_response.LocalResponseError) as error:
        return error.code
    except (KeyError, ValueError, TypeError):
        return 28
    except OSError:
        return 29


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
