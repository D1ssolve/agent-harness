"""Bounded local-only transport for an anchored Inkling candidate."""
import http.client
import ipaddress
import json
import math
from pathlib import Path
from urllib.parse import urlsplit

PROFILE = "inkling_schema"
TIMEOUT = 25
MAX_TOKENS = 4096
MAX_BODY = 256 * 1024
SCHEMA = {
    "type": "json_schema",
    "json_schema": {"name": "replacement", "strict": True, "schema": {
        "type": "object", "properties": {"new": {"type": "string"}},
        "required": ["new"], "additionalProperties": False,
    }},
}
TIME_LIMIT, INCOMPLETE, NO_CONTENT, PROTOCOL, SERVICE = range(34, 39)


class LocalResponseError(Exception):
    """Code only: never expose provider content or credentials."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def endpoint(config, *, review):
    if "local_response_profile" not in config:
        return None
    if (config["local_response_profile"] != PROFILE or review
            or config.get("edit_mode") != "exact_replace"
            or "edit_anchor" not in config
            or config.get("allow_external_transfer", False) is not False):
        raise ValueError("strict local response requires an anchored executor")
    model = config["model"]
    url = urlsplit(model["url"])
    timeout = config.get("timeout", TIMEOUT)
    if (url.scheme != "http" or url.username is not None or url.password is not None
            or url.query or url.fragment or url.path not in ("/v1", "/v1/")
            or url.hostname is None or not ipaddress.ip_address(url.hostname).is_loopback
            or url.port is None or "cost" in model
            or type(timeout) not in (int, float) or not math.isfinite(timeout)
            or not 0 < timeout <= TIMEOUT):
        raise ValueError("invalid strict local route")
    if not isinstance(model["id"], str) or not model["id"]:
        raise ValueError("invalid model ID")
    return url.hostname, url.port, timeout


def _answer(data, tokens):
    if not isinstance(data, dict):
        raise LocalResponseError(PROTOCOL)
    usage = data.get("usage")
    if isinstance(usage, dict):
        for api, internal in (("prompt_tokens", "input"), ("completion_tokens", "output"),
                              ("total_tokens", "total")):
            value = usage.get(api)
            if type(value) is int and 0 <= value < 2**63:
                tokens[internal] = value
    choices = data.get("choices")
    if (not isinstance(choices, list) or len(choices) != 1
            or not isinstance(choices[0], dict)):
        raise LocalResponseError(PROTOCOL)
    choice = choices[0]
    finish = choice.get("finish_reason")
    if finish == "length":
        raise LocalResponseError(INCOMPLETE)
    if finish != "stop":
        raise LocalResponseError(PROTOCOL)
    message = choice.get("message")
    if not isinstance(message, dict) or message.get("tool_calls"):
        raise LocalResponseError(PROTOCOL)
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise LocalResponseError(NO_CONTENT)
    return content


def complete(model, address, brief, tokens):
    host, port, timeout = address
    headers = {"Content-Type": "application/json"}
    if "key_file" in model:
        with Path(model["key_file"]).open("r", encoding="utf-8") as source:
            key = source.read(4097).strip()
        if (not 0 < len(key) <= 4096 or not key.isascii()
                or any(ord(c) < 33 or ord(c) > 126 for c in key)):
            raise ValueError("invalid local credential")
        headers["Authorization"] = "Bearer " + key
    payload = json.dumps({
        "model": model["id"], "messages": [
            {"role": "system", "content": "Return the final answer directly."},
            {"role": "user", "content": brief},
        ],
        "temperature": 0, "max_tokens": MAX_TOKENS, "stream": False,
        "reasoning_effort": "none", "response_format": SCHEMA,
        "chat_template_kwargs": {"enable_thinking": False},
    }).encode()
    # No redirect, proxy, retry or tool calls. The controller owns the total wall-clock limit.
    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        connection.request("POST", "/v1/chat/completions", body=payload, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise LocalResponseError(SERVICE)
        raw = response.read(MAX_BODY + 1)
        if len(raw) > MAX_BODY:
            raise LocalResponseError(PROTOCOL)
        return _answer(json.loads(raw), tokens)
    except TimeoutError:
        raise LocalResponseError(TIME_LIMIT) from None
    except (ValueError, RecursionError):
        raise LocalResponseError(PROTOCOL) from None
    except (OSError, http.client.HTTPException):
        raise LocalResponseError(SERVICE) from None
    finally:
        connection.close()
