"""Suggest a bounded skill revision from recurring, allowlisted failure evidence."""
import hashlib
import os
from pathlib import Path
import tempfile

from .. import skill_versions
from .failure_trends import POLICY_SHA256, TrendError, summarize

MARKER = b"## Draft learning rules from verified failures"
# Never include untrusted receipt values in generated Markdown. Only these exact
# stage/code pairs can produce a vetted recommendation; gates use arbitrary names.
RULES = {
    ("candidate", "scope_violation"): (
        "Confirm the allowed file list before editing. If a useful change would exceed it, "
        "stop and ask for an expanded task contract rather than touching another file."),
    ("executor", "invalid_response_json"): (
        "Return exactly one complete JSON value in the requested format. "
        "Verify that it parses before submitting; do not add commentary."),
    ("executor", "invalid_response_shape"): (
        "Check that the response has exactly the requested keys and types. "
        "Do not add extra fields or wrap the result in prose."),
    ("executor", "source_fragment_not_unique"): (
        "Check that the exact source fragment occurs once in the current file. "
        "If it is missing or ambiguous, request a more specific fragment instead of guessing."),
}


class SuggestionError(ValueError):
    pass


def propose_from_history(control, store, slug, base, policy_sha256, *, stage=False, min_runs=2):
    """Preview by default; an operator may explicitly archive, but never activate."""
    if type(min_runs) is not int or not 2 <= min_runs <= 20:
        raise SuggestionError("min_runs must be between 2 and 20")
    if not isinstance(policy_sha256, str) or not POLICY_SHA256.fullmatch(policy_sha256):
        raise TrendError("invalid policy digest")
    skill_versions._check_slug(slug)
    skill_versions._check_digest(base)
    report = summarize(Path(control), policy_sha256=policy_sha256)
    supported = []
    for row in report["recurring"]:
        stage_name, reason = row["stage"], row["reason"]
        # Require the normal bucket and absence of a named check, not a guessed gate category.
        if (row["runs"] >= min_runs and row["bucket"] == stage_name and row["check"] is None
                and (stage_name, reason) in RULES):
            supported.append({"stage": stage_name, "reason": reason, "runs": row["runs"]})
    supported.sort(key=lambda row: (row["stage"], row["reason"]))
    result = {"version": 1, "status": "no_proposal", "policy_sha256": policy_sha256,
              "min_runs": min_runs, "runs_considered": report["runs_considered"], "base": base,
              "candidate": None, "evidence": supported}
    if not supported:
        return result
    with tempfile.TemporaryDirectory(prefix="commitverdict-skill-proposal-") as tmp:
        source = Path(tmp) / "base.md"
        skill_versions.export(os.fspath(store), slug, base, os.fspath(source))
        data = source.read_bytes()
        if MARKER in data:
            raise SuggestionError("base already contains generated learning rules; review it first")
        newline = b"\r\n" if b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"") else b"\n"
        lines = [b"", MARKER, b"", *(
            b"- " + RULES[row["stage"], row["reason"]].encode("ascii") for row in supported
        )]
        proposal = data + (b"" if data.endswith(newline) else newline) + newline.join(lines) + newline
        if len(proposal) > skill_versions.MAX_BYTES:
            raise SuggestionError("generated skill exceeds the size limit")
        digest = hashlib.sha256(proposal).hexdigest()
        if stage:
            draft = Path(tmp) / "draft.md"
            draft.write_bytes(proposal)
            actual = skill_versions.propose(os.fspath(store), slug, base, os.fspath(draft))
            if actual != digest:
                raise SuggestionError("archived revision does not match the generated draft")
        result.update(status="staged" if stage else "preview", candidate=digest)
        result["rules"] = [RULES[row["stage"], row["reason"]] for row in supported]
        return result
