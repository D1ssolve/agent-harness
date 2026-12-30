"""Traceable specification drafts. This module does not admit or execute a policy."""
from __future__ import annotations

import hashlib
import re

# Deliberately recognize a limited Markdown grammar. Everything else is visible
# in the coverage report instead of silently being treated as understood.
HEADING = re.compile(r"^(#{1,6})\s+(.+?)(?:\s+#+)?$")
REQUIREMENT = re.compile(r"^Requirement\s*:\s*(.+)$", re.I)
SCENARIO = re.compile(r"^(?:Acceptance\s+)?Scenario\s*:\s*(.+)$", re.I)
CHECKBOX = re.compile(r"^(?:[-*+]\s+|\d+[.)]\s+)\[[ xX]\]\s+(.+)$")
SPEC_ID = re.compile(
    r"^(?:[-*+]\s+|\d+[.)]\s+)(?:\*\*)?((?:FR|NFR|SC)-\d+)(?:\*\*)?\s*:\s*(.+)$", re.I
)
GWT = re.compile(r"^(?:[-*+]\s+|\d+[.)]\s+)?(?:\*\*)?(Given|When|Then|And|But)(?:\*\*)?[,: ]+\s*(.+)$", re.I)
NORMATIVE = re.compile(r"\b(?:MUST|SHALL|SHOULD)(?:\s+NOT)?\b")
STRUCTURAL = re.compile(
    r"^(?:(?:ADDED|MODIFIED)\s+)?(?:requirements|functional requirements|non[- ]functional requirements|"
    r"scenarios|user scenarios(?:\s*&\s*testing)?|acceptance scenarios|acceptance criteria|success criteria|"
    r"acceptance tests|tasks|measurable outcomes)$", re.I
)
DELTA = re.compile(r"^(REMOVED|RENAMED)\s+Requirements\b", re.I)
FENCE = re.compile(r"^(`{3,}|~{3,})(.*)$")


def _ranges(rows):
    """Compact adjacent source line classifications without losing locations."""
    spans = []
    for number, status, reason, criterion in rows:
        key = (status, reason, criterion)
        if spans and spans[-1]["end"] == number - 1 and spans[-1]["key"] == key:
            spans[-1]["end"] = number
        else:
            spans.append({"start": number, "end": number, "key": key})
    for span in spans:
        status, reason, criterion = span.pop("key")
        span.update(status=status, reason=reason)
        if criterion is not None:
            span["criterion"] = criterion
    return spans


def _draft_questions(spec):
    """Additional review prompts, not semantic proofs or new admission rules."""
    extra = []
    positive = {}
    negative = {}
    for number, text in enumerate(spec["criteria"], 1):
        for code, pattern, question in (
            ("exceptions", r"\b(?:unless|except|otherwise)\b", "Resolve exception precedence and test the default case."),
            ("alternatives", r"\b(?:either|and/or)\b", "Clarify inclusive/exclusive alternatives; test both and neither."),
            ("recovery", r"\b(?:recover\w*|retry|timeout|fallback|failover)\b", "Define the terminal state and behavior after restart."),
            ("vague", r"\b(?:reasonable|appropriate|as needed|etc\.)", "Replace the vague phrase with an observable bound."),
        ):
            if re.search(pattern, text, re.I):
                extra.append({"criterion": number, "category": code, "question": question, "status": "review"})
        # Compare only identical clauses with opposite explicit modal polarity.
        # Do not guess paraphrase equivalence or resolve exceptions.
        for clause in text.splitlines():
            modal = re.fullmatch(r"(.+?)\s+(MUST|SHALL)\s+(NOT\s+)?(.+?)[.!]?", clause.strip(), re.I)
            if modal:
                key = re.sub(r"\s+", " ", f"{modal[1]} {modal[4]}".casefold()).strip()
                (negative if modal[3] else positive).setdefault(key, set()).add(number)
    for key in sorted(positive.keys() & negative.keys()):
        for yes in sorted(positive[key]):
            for no in sorted(negative[key]):
                extra.append({"criterion": yes, "related_criterion": no, "category": "possible_polarity_conflict",
                              "question": "The same clause has opposite modal polarity. Confirm scope and exceptions.",
                              "status": "review"})
    return extra


def draft_markdown(raw: bytes, *, fallback_goal: str):
    lines = raw.decode("utf-8-sig").splitlines()
    if len(lines) > 20_000:
        raise ValueError("too_many_specification_lines")
    title = None
    criteria = []
    sources = []
    rows = []
    fence = None
    removed_level = None
    html_comment = False
    active = None

    def mark(number, status, reason, criterion=None):
        rows.append((number, status, reason, criterion))

    def start(number, value, kind, *, identifier=None):
        if len(criteria) >= 256:
            raise ValueError("too_many_criteria")
        criteria.append(value)
        entry = {"criterion": len(criteria), "kind": kind, "lines": [number]}
        if identifier is not None:
            entry["source_id"] = identifier
        sources.append(entry)
        mark(number, "mapped", kind, entry["criterion"])
        return entry

    def extend(number, line, entry):
        criteria[entry["criterion"] - 1] += "\n" + line
        entry["lines"].append(number)
        mark(number, "mapped", entry["kind"], entry["criterion"])

    for number, original in enumerate(lines, 1):
        line = original.strip()
        if fence is not None:
            marker = FENCE.fullmatch(line)
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            if line:
                mark(number, "uncovered", "fenced_material")
            continue
        if not line:
            continue
        if html_comment:
            html_comment = "-->" not in line
            active = None
            mark(number, "uncovered", "html_comment")
            continue
        if original.startswith(("    ", "\t")):
            active = None
            mark(number, "uncovered", "indented_material")
            continue
        marker = FENCE.fullmatch(line)
        if marker:
            fence = marker[1]
            active = None
            mark(number, "uncovered", "fenced_material")
            continue
        if "<!--" in line:
            html_comment = "-->" not in line.split("<!--", 1)[1]
            active = None
            mark(number, "uncovered", "html_comment")
            continue
        heading = HEADING.fullmatch(line)
        if heading:
            depth, value = len(heading[1]), heading[2]
            active = None
            if removed_level is not None and depth <= removed_level:
                removed_level = None
            if removed_level is not None:
                mark(number, "uncovered", "delta_requires_operator_review")
                continue
            if DELTA.match(value):
                removed_level = depth
                mark(number, "uncovered", "delta_requires_operator_review")
                continue
            if depth == 1 and title is None:
                title = value
                mark(number, "goal", "title")
                continue
            match = REQUIREMENT.fullmatch(value)
            if match:
                active = start(number, match[1], "requirement")
                continue
            match = SCENARIO.fullmatch(value)
            if match:
                active = start(number, match[1], "scenario")
                continue
            if STRUCTURAL.fullmatch(value):
                mark(number, "structure", "section_heading")
            else:
                mark(number, "uncovered", "unrecognized_heading")
            continue
        if removed_level is not None:
            mark(number, "uncovered", "delta_requires_operator_review")
            continue
        match = SPEC_ID.fullmatch(line)
        if match:
            active = start(number, match[2], "named_requirement", identifier=match[1].upper())
            continue
        match = CHECKBOX.fullmatch(line)
        if match:
            active = start(number, match[1], "checkbox")
            continue
        match = GWT.fullmatch(line)
        if match:
            if active is not None and active["kind"] == "scenario":
                extend(number, line, active)
            elif match[1].lower() == "given":
                active = start(number, line, "scenario")
            else:
                active = None
                mark(number, "uncovered", "orphan_scenario_clause")
            continue
        if NORMATIVE.search(re.sub(r"`+[^`]*`+", "", line)) and not line.startswith((">", "|", "<", "#")):
            if active is not None and active["kind"] == "requirement":
                extend(number, line, active)
            else:
                active = start(number, line, "normative_clause")
            continue
        # FR/NFR/SC and checkbox continuation lines may be Markdown-indented;
        # they should never disappear. Restrict to contiguous nonempty text.
        if (active is not None and active["kind"] in ("named_requirement", "checkbox", "normative_clause")
                and original.startswith("  ") and not line.startswith((">", "|", "<", "#", "- ", "* ", "+ "))
                and number == active["lines"][-1] + 1):
            extend(number, line, active)
            continue
        active = None
        mark(number, "uncovered", "unrecognized_material")

    # Keep the core spec shape unchanged. Repeated criteria are rejected by the
    # verifier rather than silently discarded; source spans are draft metadata.
    spec = {"goal": title or fallback_goal, "criteria": criteria}
    spans = _ranges(rows)
    counts = {status: sum(s["end"] - s["start"] + 1 for s in spans if s["status"] == status)
              for status in ("goal", "mapped", "structure", "uncovered")}
    return {"spec": spec, "source_sha256": hashlib.sha256(raw).hexdigest(), "format": "markdown",
            "review_required": True,
            "coverage": {"nonblank_lines": len(rows), "line_counts": counts,
                         "criteria": sources, "spans": spans,
                         "complete": counts["uncovered"] == 0},
            "draft_findings": _draft_questions(spec)}


def draft_json(raw: bytes, spec):
    return {"spec": spec, "source_sha256": hashlib.sha256(raw).hexdigest(), "format": "json",
            "review_required": True, "coverage": None, "draft_findings": _draft_questions(spec)}
