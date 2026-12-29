"""Native OmO command syntax and the engineering project's tool policy."""
import re
from pathlib import Path

GUIDE = {
    "direct": "One bounded edit with a clear solution.",
    "goal": "An objective with measurable completion criteria and follow-up turns.",
    "ultrawork": "Complex implementation requiring sustained verification.",
    "ulw-plan": "Explicit request for a written plan before implementation.",
    "ulw-execute": "Execute an existing approved .omo/plans/<plan>.md in the base commit.",
    "ulw-loop": "Checkpointed implementation with evidence per milestone.",
    "ulw-research": "Explicit deep investigation with a verified research artifact.",
    "mass-ulw": "Independent workstreams with dependencies requiring a native workflow graph.",
}
# OmO defers MCP tools behind tool_search; a listed name activates on its first call.
# Without a Serena entry in the user's mcp.json these names are inert.
SERENA_TOOLS = ("tool_search", "mcp_serena_find_symbol", "mcp_serena_find_referencing_symbols",
                "mcp_serena_get_symbols_overview", "mcp_serena_search_for_pattern",
                "mcp_serena_get_diagnostics_for_file")
BASE_TOOLS = ("read", "edit", "write", *SERENA_TOOLS)
GOAL_TOOLS = ("get_goal", "update_goal")
# These workflows need capabilities beyond the bounded editing profile. The
# operator supplies the tools for their project; a model cannot modify them.
EXTRA = {
    "ulw-plan": {"task", "bash"}, "ulw-execute": {"task", "workflow"},
    "ulw-research": {"task"}, "ulw-loop": {"eval", "task"}, "mass-ulw": {"workflow"},
}


BOUND_OPTIONAL = ("ulw-plan", "ulw-execute", "mass-ulw")


def tools_for(project, workflow):
    if not isinstance(workflow, str) or workflow not in GUIDE:
        raise ValueError("unknown_workflow")
    config = project.get("native_workflow_tools", {})
    extra = config.get(workflow, [])
    if not isinstance(extra, list) or any(not isinstance(x, str) or
            not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", x) for x in extra):
        raise ValueError("invalid_workflow_tool_policy")
    if not EXTRA.get(workflow, set()).issubset(extra):
        raise ValueError("workflow_tools_not_configured")
    base = BASE_TOOLS + (GOAL_TOOLS if workflow in ("goal", "ulw-loop") else ())
    return list(dict.fromkeys((*base, *extra)))


def command_row(commands, workflow):
    name = "goal" if workflow == "goal" else "skill:" + workflow
    rows = [r for r in commands if r.get("name") == name]
    if len(rows) != 1:
        return None
    row = rows[0]
    source = row.get("sourceInfo", {})
    if workflow == "goal":
        valid = (row.get("syntax"), source.get("path"), source.get("source")) == (
            "slash", "<builtin:goal>", "builtin")
    else:
        valid = (row.get("syntax"), row.get("source"), source.get("source"), source.get("scope")) == (
            "dollar", "skill", "extension:omo", "system")
    return row if valid else None


def validate_plan(workflow, plan):
    if workflow == "ulw-execute":
        if not isinstance(plan, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", plan):
            raise ValueError("expected_plan_basename")
    elif plan is not None:
        raise ValueError("plan_only_for_ulw_execute")


def invocation(workflow, brief, plan, cwd):
    validate_plan(workflow, plan)
    if workflow == "ulw-execute":
        file = Path(cwd) / ".omo" / "plans" / (plan + ".md")
        if not file.is_file() or file.resolve() != file:
            raise ValueError("native_plan_missing")
        return "$ulw-execute " + plan
    # The brief is a JSON document. Preserve literal inline dollar skill references
    # as JSON escapes so only the chosen leading command can expand them.
    brief = brief.replace("$skill:", r"\u0024skill:")
    if workflow == "goal":
        return "/goal " + brief
    return "$" + workflow + " " + brief


# Hermes classifies natural language (including negation) before invoking the tool.
# Do not scan code, project text or a quoted command for routing instructions.
INTENTS = {"bounded_edit": "direct", "measurable_goal": "goal", "complex_implementation": "ultrawork",
           "plan_first": "ulw-plan", "execute_plan": "ulw-execute", "milestones": "ulw-loop",
           "investigation": "ulw-research", "parallel_streams": "mass-ulw"}


def choose(workflow, intent, plan):
    if intent is not None and (not isinstance(intent, str) or intent not in INTENTS):
        raise ValueError("unknown_workflow_intent")
    if workflow == "auto":
        workflow = INTENTS.get(intent, "ulw-execute" if plan else "direct")
    if not isinstance(workflow, str) or workflow not in GUIDE:
        raise ValueError("unknown_workflow")
    validate_plan(workflow, plan)
    return workflow


def recommend(catalog, intent, allowed=None):
    if not isinstance(intent, str) or intent not in INTENTS:
        raise ValueError("unknown_workflow_intent")
    return pick(catalog, INTENTS[intent], ALTERNATIVES.get(intent, ()), allowed)


def pick(catalog, preferred, alternatives=(), allowed=None):
    """The first installed and enabled candidate. Candidates outside the operator's risk
    policy are dropped; when none remain, the policy's own workflows replace them in the
    operator's order. A policy never falls back to a workflow it does not permit."""
    candidates = [preferred, *alternatives]
    if allowed is not None:
        candidates = [name for name in candidates if name in allowed] or list(allowed)
    indexed = {row["workflow"]: row for row in catalog}
    usable = [name for name in candidates if indexed[name]["installed"] and indexed[name]["enabled"]]
    return dict(indexed[(usable or candidates)[0]], preferred=preferred, available=bool(usable))


def risk_allowed(project, paths):
    """Workflows the operator permits for a task scoped to paths, or None when no rule applies.

    Rules watch literal files of the operator's profile, so a misspelled or foreign path is
    rejected rather than silently never matching. They match the enforced scope, never task
    text. Each matching rule narrows the permitted set; the last match's order is preferred."""
    policy = project.get("workflow_risk")
    if policy is None:
        return None

    def names(value):
        return (isinstance(value, list) and bool(value)
                and all(isinstance(name, str) and name in GUIDE for name in value)
                and len(set(value)) == len(value))

    rules = policy.get("rules", []) if isinstance(policy, dict) else None
    if (not isinstance(rules, list) or set(policy) - {"default", "rules"}
            or "default" in policy and not names(policy["default"])
            or any(not isinstance(rule, dict) or set(rule) != {"paths", "workflows"}
                   or not isinstance(rule["paths"], list) or not rule["paths"]
                   or not all(isinstance(path, str) for path in rule["paths"])
                   or not names(rule["workflows"]) for rule in rules)):
        raise ValueError("invalid_workflow_risk_policy")
    if any(path not in project["allowed_paths"] for rule in rules for path in rule["paths"]):
        raise ValueError("risk_rule_path_outside_profile")
    allowed = policy.get("default")
    for rule in rules:
        if set(rule["paths"]).intersection(paths):
            allowed = [name for name in rule["workflows"] if allowed is None or name in allowed]
    if allowed == []:
        raise ValueError("risk_policy_allows_no_workflow")
    return allowed


# These intents allow sequential implementation when richer orchestration is unavailable.
# Planning, investigation and execution of an approved plan have distinct deliverables.
ALTERNATIVES = {"milestones": ("goal",), "parallel_streams": ("ultrawork",),
                "complex_implementation": ("goal",)}
