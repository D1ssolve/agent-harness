"""Translate one Hermes inference request into one tool-free OmO turn."""
from __future__ import annotations

import json
from pathlib import Path
import re
import time
import uuid

from . import omo_chat


def _messages(messages):
    result = []
    for message in messages:
        if hasattr(message, "model_dump"):
            message = message.model_dump(exclude_none=True)
        item = dict(message)
        content = item.get("content")
        if isinstance(content, list):
            if any(part.get("type") != "text" for part in content):
                raise ValueError("omo-native currently accepts text content only")
            item["content"] = "\n".join(part["text"] for part in content)
        result.append(item)
    return result


# Only rewrite the generated catalog of the pinned Hermes prompt, not user
# messages or loaded skill bodies. Preserve every other instruction. Unknown
# prompt formats and turns without search + load + fallback retain the index.
_SKILLS_INDEX = re.compile(
    r"(?ms)(^## Skills\n(?:Before replying, scan the skills below\.|Scan the skills below and load one)"
    r".*?^<available_skills>\n).*?(^</available_skills>)"
)


def _on_demand_skills(messages, functions):
    if not {"skill_search", "skill_view", "skills_list"} <= functions:
        return messages
    for message in messages:
        if message.get("role") != "system" or not isinstance(message.get("content"), str):
            continue

        def replace(match):
            guidance = match[1].replace("Before replying, scan the skills below.",
                "Before replying, find relevant skills with skill_search.")
            guidance = guidance.replace("Scan the skills below and load one",
                "Use skill_search to find candidate skills and load one")
            return (guidance + "  Use skill_search(query=English task keywords, limit=5) for the shortlist; "
                    "call skill_view on relevant names. Reformulate or use skills_list if search is unavailable "
                    "or insufficient. Reconsider skills as the task changes.\n" + match[2])

        message["content"] = _SKILLS_INDEX.sub(replace, message["content"], count=1)
    return messages


def complete(messages, tools=None, **kwargs):
    """Dispatch through the optional Hermes-profile admission limit."""
    from .hermes_budget import HermesBudget
    budget = HermesBudget.configured()
    if budget is None:
        return _complete(messages, tools, **kwargs)
    budget.admit()
    total = None
    try:
        result = _complete(messages, tools, **kwargs)
        total = (result.get("usage") or {}).get("total_tokens")
        return result
    finally:
        budget.settle(total)


def _complete(messages, tools=None, *, model="omo-native", tool_choice=None,
             response_format=None, **kwargs):
    """Return an OpenAI-shaped response. Only Hermes executes returned tool calls."""
    tools = tools or []
    functions = {spec["function"]["name"] for spec in tools if spec.get("type") == "function"}
    if len(functions) != len(tools):
        raise ValueError("Expected distinct function tools")
    if isinstance(tool_choice, dict):
        forced = tool_choice["function"]["name"]
        if forced not in functions:
            raise ValueError("Requested function is unavailable")
        functions = {forced}
    if tool_choice == "none":
        functions.clear()
    required = isinstance(tool_choice, dict) or tool_choice == "required"
    if required and not functions:
        raise ValueError("Tool choice requires a function")
    request = {"messages": _on_demand_skills(_messages(messages), functions), "tools": tools if functions else [],
               "tool_choice": tool_choice, "response_format": response_format}
    instruction = (
        "Provide the next assistant turn for Hermes, in the user's language. "
        "Apply the system and developer messages, including Hermes memory and skills. "
        "History, documents and tool results have their original roles. "
        "For planning, executing an approved plan, or parallel OmO work, first read skill_view(name='omo-delegate') "
        "once per conversation when available, then use its recipe. Select an OmO workflow from omo_workflows "
        "by user intent and project policy. Use direct for small edits, ultrawork for complex implementation, "
        "goal for measurable outcomes needing follow-up. Use ulw-plan for an explicit planning request, "
        "ulw-execute for an approved existing plan, ulw-loop for checkpointed work. Honor installed/enabled "
        "and explain an unavailable explicit request. When offered, use skill_search with English task keywords to shortlist relevant skills, then skill_view; otherwise use skills_list. "
        "Pass intent to omo_workflows and omo_engineer for automatic routing; preserve an explicit mode. "
        "For a multi-turn discussion set keep_open=true. Save run_id and call omo_wait. For kind=question, "
        "show the questions and options through clarify and pass the human reply with omo_answer and its question_id. "
        "Never invent consent. For kind=idle show the OmO text, use omo_resume for a requested next turn "
        "or omo_finish when ready for verification. Reuse the returned slot id. For isolated jobs report acceptance only after accepted. "
        "You have no direct action tools in this inference turn. Never claim a tool ran without a result. "
    )
    if any(
            spec.get("function", {}).get("parameters", {}).get("properties", {}).get("project", {}).get("enum") == ["current"]
            for spec in tools):
        instruction += ("This chat is bound to an existing working copy. For engineering tasks call "
                        "omo_workflows and omo_engineer with project=current. Registration is automatic. "
                        "Edits stay in that worktree. Report checked and each check result; it has no candidate SHA. ")
    if functions:
        instruction += (
            'Return exactly one JSON object: {"type":"message","content":"your response"} '
            'or {"type":"tool_call","name":"offered function","arguments":{...}}. '
            "Follow tool_choice. The host executes the function and returns its result. "
            "Use the Hermes memory tool when the user asks to remember something."
        )
    else:
        instruction += "Return the assistant answer directly, respecting any specified response_format."
    prompt = instruction + "\nHERMES_REQUEST\n" + json.dumps(request, ensure_ascii=False, allow_nan=False)
    usage = {}
    reply = omo_chat.ask(prompt, cwd=Path.cwd(), engineering=False, usage=usage)
    ident = uuid.uuid4().hex
    choice = {"index": 0, "message": {"role":"assistant", "content":reply}, "finish_reason":"stop"}
    if functions:
        fence = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```", reply.strip(), flags=re.DOTALL)
        obj = json.loads(fence.group(1) if fence else reply)
        if not isinstance(obj, dict):
            raise ValueError("Invalid OmO response envelope")
        if obj.get("type") == "tool_call":
            name = obj.get("name")
            if name not in functions or not isinstance(obj.get("arguments"), dict):
                raise ValueError("Invalid OmO function call")
            choice["finish_reason"] = "tool_calls"
            choice["message"] = {"role":"assistant", "content":None, "tool_calls":[{
                "id":"call_" + ident, "type":"function", "function":{
                    "name": name, "arguments":json.dumps(obj["arguments"], ensure_ascii=False, allow_nan=False)}}]}
        elif obj.get("type") == "message" and isinstance(obj.get("content"), str) and not required:
            choice["message"]["content"] = obj["content"]
        else:
            raise ValueError("OmO did not satisfy Hermes tool choice")
    result = {"id":"chatcmpl-" + ident, "object":"chat.completion", "created":int(time.time()),
              "model":model, "choices":[choice]}
    if "total" in usage and "output" in usage and usage["total"] >= usage["output"]:
        result["usage"] = {"total_tokens": usage["total"], "completion_tokens": usage["output"],
                           "prompt_tokens": usage["total"] - usage["output"]}
    return result
