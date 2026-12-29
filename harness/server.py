"""Local MCP stdio server. Only the operator provisions named jobs and executable argv."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from harness import __version__, verification
from harness.controller import live_worktree, loop
from harness.executors import profiles
from harness.omo import dialogue, execution_plan, workflows
from harness.omo.native import Native
from harness.workspace import authorized, binding, scope_dir, session_binding

CONTROLLER = ROOT / "harness/controller"


def policy(data, *, external=None):
    def command(item, typ):
        return typ(item["name"], tuple(item["argv"]))
    conditional = data.get("conditional_gates", [])
    if (not isinstance(conditional, list) or any(not isinstance(rule, dict)
            or set(rule) != {"name", "argv", "paths"}
            or not isinstance(rule["name"], str)
            or not isinstance(rule["argv"], list) or not all(isinstance(arg, str) for arg in rule["argv"])
            or not isinstance(rule["paths"], list) or not all(isinstance(path, str) for path in rule["paths"])
            for rule in conditional)):
        raise ValueError("invalid conditional gate configuration")
    isolation, runtimes = data.get("isolation", "none"), data.get("runtimes", [])
    if (not isinstance(isolation, str) or not isinstance(runtimes, list)
            or not all(isinstance(path, str) for path in runtimes)):
        raise ValueError("invalid isolation configuration")
    return loop.Policy(
        verification=verification.load_registry(data.get("verification"), data["allowed_paths"], data.get("repo")),
        external=external,
        routes=tuple(command(x, loop.Route) for x in data["routes"]),
        gates=tuple(command(x, loop.Gate) for x in data["gates"]),
        reviewer=command(data["reviewer"], loop.Gate),
        allowed_paths=tuple(data["allowed_paths"]), max_attempts=data["max_attempts"],
        step_seconds=data["step_seconds"], total_seconds=data["total_seconds"],
        max_cost_usd=data.get("max_cost_usd"),
        conditional_gates=tuple(loop.ConditionalGate(command(rule, loop.Gate), tuple(rule["paths"]))
                                for rule in conditional),
        isolation=isolation, runtimes=tuple(runtimes),
        native_proposal_only=data.get("native_proposal_only", False),
        max_tokens_by_role=data.get("max_tokens_by_role", {}),
        shared_hermes_budget=data.get("shared_hermes_budget"), docker_verifier=data.get("docker_verifier"))


def read_job(control, name, selected=None):
    if selected:
        if name != "current":
            raise ValueError("expected_current_worktree")
        if binding(selected["root"]) != selected:
            raise ValueError("worktree_changed")
        optional = {}
        config = control / "workflows.json"
        if config.is_file():
            grants = json.loads(config.read_text())
            if grants["binding"] == selected:
                optional = {mode: sorted(workflows.EXTRA[mode]) for mode in grants["modes"]
                            if mode in workflows.BOUND_OPTIONAL}
        return {"native_workflow_tools": optional, "repo": selected["root"], "worktree_binding": selected, "allow_native_engineering": True,
                "allowed_paths": [], "routes": []}

    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name):
        raise ValueError("invalid job name")
    data = json.loads((control / "jobs" / (name + ".json")).read_text(),
                      object_pairs_hook=loop._unique_keys)
    data = profiles.normalize_job(data, control / "executor-profile.json")
    if not Path(data["repo"]).is_absolute():
        raise ValueError("absolute repo required")
    if data.get("verification") is not None:
        if "worktree_binding" in data:
            raise ValueError("verification_requires_disposable_checkout")
        spec = data["verification"]["spec"]
        goal = data.get("executor", {}).get("task", data.get("native_baseline_task"))
        if goal is not None and goal != spec["goal"]:
            raise ValueError("verification_goal_mismatch")
    loop._validate(policy(data))
    return data


def child(folder):
    data = json.loads((folder / "job.json").read_text())
    options = {"cancel_file": folder / "cancel", "contract": data.get("task_contract")}
    try:
        if "worktree_binding" in data:
            return live_worktree.run(folder, data["worktree_binding"])
        loop.run(Path(data["repo"]), folder / "run", policy(data), **options)
    except BlockingIOError:
        # An orphan step supervisor can own the run lock until its original deadline.
        import time
        deadline = loop.status(folder / "run")["deadline"] + 5
        while time.time() < deadline:
            time.sleep(.25)
            try:
                loop.run(Path(data["repo"]), folder / "run", policy(data), **options)
                return
            except BlockingIOError:
                continue
        raise
    except Exception as error:
        (folder / "error").write_text(type(error).__name__)
        raise


def summary(folder, *, include_pending=False):
    if not folder.is_dir():
        raise ValueError("unknown run")
    state = folder / "run" / "state.json"
    result = loop.status(folder / "run") if state.exists() else {"status": "queued"}
    if (folder / "error").exists():
        result.update(status="error", reason=(folder / "error").read_text())
    if result["status"] in {"queued", "running"}:
        with (folder / "owner.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result["status"] = "interrupted"
            except BlockingIOError:
                pass
    slots = []
    spec = folder / "native-task.json"
    if spec.exists():
        task = json.loads(spec.read_text())
        if (result["status"] in {"queued","running"} and not (folder / "cancel").exists()
                and (folder / "dialogue.sqlite").exists()):
            slots = dialogue.pending(folder)
        result["progress"] = dialogue.progress(folder, result, slots)
        result["project"] = task.get("project")
        result["workflow"] = task.get("workflow", "direct")
        if task.get("interactive"):
            result["keep_open"] = task["keep_open"]
            if task.get("auto_intent"):
                result.update(intent=task["auto_intent"], preferred_workflow=task["requested_workflow"])
    executor = folder / "executor-profile.json"
    if executor.exists():
        configured = json.loads(executor.read_text())["executor"]
        result["executor"] = configured["kind"]
        result["requested_model"] = configured["model"]
    if include_pending:
        result["pending"] = slots
    return {k: v for k, v in result.items() if k not in {"events", "allocated", "policy", "repo"}}


def launch(folder):
    with (folder / "owner.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        (folder / "error").unlink(missing_ok=True)
        proc = subprocess.Popen([sys.executable, "-I", __file__, str(folder), "--run"], pass_fds=(lock.fileno(),),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            cwd=ROOT, env={"PATH": os.defpath}, start_new_session=True)
        threading.Thread(target=proc.wait, daemon=True).start()


TOOLS = {
    "omo_sessions": ("List native engineering runs in this workspace, including progress and waiting state.", None),
    "omo_health": ("Probe the installed OmO RPC without a provider call.", None),
    "omo_execution_plan": ("Preview the execution environment. Does not launch a model, Docker, or host tools. A selected worktree is used only on explicit request.", "operation"),
    "omo_workflows": ("Discover native workflows for a project, their intended use, availability and tool policy. No model call.", "project"),
    "job_start": ("Run an operator-provisioned job in isolation.", "job"),
    "job_status": ("Read durable run state and candidate commit.", "run_id"),
    "job_cancel": ("Stop this run and discard its active candidate.", "run_id"),
    "job_resume": ("Recover an interrupted job within its original budget.", "run_id"),
    "omo_wait": ("Wait up to timeout_seconds for task questions, an idle turn, or job completion. Save the run_id.", "run_id"),
    "omo_answer": ("Forward the human's exact reply to the specified task question. Return delivery state. Then wait.", "run_id"),
    "omo_resume": ("Send a human-requested follow-up at an idle turn in the same live OmO session.", "run_id"),
    "omo_finish": ("Release the idle session for independent build, tests and review.", "run_id"),
    "omo_engineer": ("Choose the workflow that fits the task from omo_workflows, pass relevant memories and a stable request_id. Poll job_status for the verified result.", "project"),
}


TASK_SCHEMA = {"anyOf": [
    {"type": "string", "minLength": 1},
    {"type": "object", "additionalProperties": False, "required": ["goal", "criteria"],
     "properties": {
         "goal": {"type": "string", "minLength": 1},
         "criteria": {"type": "array", "minItems": 1, "maxItems": 20, "uniqueItems": True,
                      "items": {"type": "string", "minLength": 1}},
         "allowed_paths": {"type": "array", "minItems": 1, "uniqueItems": True,
                           "items": {"type": "string", "minLength": 1},
                           "description": "Optional subset of literal files in the operator's isolated profile."},
     }},
]}


def parse_task(value):
    if isinstance(value, str) and value.strip() and len(value.encode()) <= 32000:
        return value, None
    if isinstance(value, dict) and {"goal", "criteria"} <= set(value) <= {"goal", "criteria", "allowed_paths"}:
        goal, criteria = value["goal"], value["criteria"]
        scope = value.get("allowed_paths")

        def text(item):
            return isinstance(item, str) and bool(item.strip())

        def unique_strings(items, limit):
            return (isinstance(items, list) and 0 < len(items) <= limit
                    and all(text(item) for item in items) and len(items) == len(set(items)))

        if (text(goal) and unique_strings(criteria, 20)
                and ("allowed_paths" not in value or unique_strings(scope, 256))
                and len(json.dumps(value, ensure_ascii=False).encode()) <= 32000):
            return goal, {"goal": goal, "criteria": criteria, "allowed_paths": sorted(scope) if scope else None}
    raise ValueError("invalid_task_contract" if isinstance(value, dict) else "Invalid task")


def start_job(control, args, task=None, workflow="direct", plan=None, keep_open=False, auto_intent=None,
              selected=None, contract=None, auto=False):
    interactive = task is not None
    data = read_job(control, args["job"], selected)
    if "executor" in data and interactive:
        raise ValueError("executor_registered_direct_only")
    baseline = data.get("native_baseline_task")
    native_attempts = data.get("native_baseline_attempts", 1)
    if type(native_attempts) is not int or not 1 <= native_attempts <= 3:
        raise ValueError("Native baseline attempts must be an integer from 1 to 3")
    if task is None and baseline is not None:
        if not isinstance(baseline, str) or not baseline.strip():
            raise ValueError("Invalid baseline task")
        task = baseline
    proposal = data.get("native_proposal_only") is True
    if proposal and (interactive or baseline is None or "worktree_binding" in data or workflow != "direct"
                     or plan is not None or keep_open or auto_intent is not None or contract is not None
                     or data.get("isolation") not in ("bwrap", "docker")):
        # First scope: an operator-registered, noninteractive direct baseline with disposable offline verification.
        raise ValueError("native_proposal_unsupported")
    block_mcp = data.get("native_block_mcp", False)
    if type(block_mcp) is not bool:
        raise ValueError("invalid_native_block_mcp")
    if block_mcp and (interactive or baseline is None or "worktree_binding" in data or workflow not in {"direct", "goal"}
                      or plan is not None or keep_open or auto_intent is not None or contract is not None):
        # Operator opt-in only for a registered, noninteractive direct or goal baseline in a disposable checkout.
        raise ValueError("native_block_mcp_unsupported")
    if task is not None and data.get("isolation", "none") != "none" and not proposal:
        # Native OmO needs cloud provider access, which offline isolation never grants.
        # Proposal mode keeps only the exact no-tool adapter outside the jail; gates stay confined.
        raise ValueError("isolation_excludes_native_engineering")
    request = args.get("request_id")
    if request is not None and (not isinstance(request, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", request)):
        raise ValueError("invalid request_id")
    if task is not None and data.get("allow_native_engineering") is not True:
        raise ValueError("Native engineering requires an operator-enabled project")
    namespace = ("native/" if task is not None else "") + args["job"]
    if "worktree_binding" in data:
        namespace += "/" + json.dumps(data["worktree_binding"], sort_keys=True)
    run_id = uuid.uuid5(uuid.NAMESPACE_OID, namespace + "/" + request) if request else uuid.uuid4()
    directory = control / "runs"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = directory / str(run_id)
    with (directory / ".submit.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if folder.exists():
            if task is not None:
                previous = json.loads((folder / "native-task.json").read_text())
                if (previous["task"], previous.get("requested_workflow", previous.get("workflow", "direct")),
                        previous.get("plan"), previous.get("keep_open", False), previous.get("auto_intent"),
                        previous.get("contract"), previous.get("auto_selected", auto)) != (
                        task, workflow, plan, keep_open, auto_intent, contract, auto):
                    if contract is not None or previous.get("contract") is not None:
                        raise ValueError("request_id_contract_conflict")
                    raise ValueError("request_id already used for a different task or workflow")
            return folder
        if interactive and data.get("verification") is not None:
            spec = data["verification"]["spec"]
            if not contract or spec != {key: contract[key] for key in ("goal", "criteria")}:
                raise ValueError("verification_contract_mismatch")
        allowed = None
        if task is not None:
            # Validate operator risk rules against the original profile, then evaluate the
            # task's enforced scope. Neither task text nor an explicit mode can relax them.
            allowed = workflows.risk_allowed(data, (contract or {}).get("allowed_paths") or data["allowed_paths"])
        if contract is not None:
            if "worktree_binding" in data:
                raise ValueError("task_contract_requires_isolated_project")
            scope = contract["allowed_paths"]
            if scope is not None:
                if not set(scope).issubset(data["allowed_paths"]):
                    raise ValueError("task_scope_exceeds_operator_profile")
                if data.get("verification") and set(scope) != set(data["allowed_paths"]):
                    raise ValueError("verification_requires_registered_scope")
                data["allowed_paths"] = scope
                rules = []
                for rule in data.get("conditional_gates", []):
                    paths = [path for path in rule["paths"] if path in scope]
                    if paths:
                        rules.append({**rule, "paths": paths})
                data["conditional_gates"] = rules
            body = json.dumps(contract, sort_keys=True, separators=(",", ":"))
            data["task_contract"] = {"version": 1, "sha256": hashlib.sha256(body.encode()).hexdigest(),
                                     "criteria_count": len(contract["criteria"])}
        with tempfile.TemporaryDirectory(dir=directory) as staging:
            staged = Path(staging) / "job"
            staged.mkdir(mode=0o700)
            if task is not None:
                requested_workflow = workflow
                # An explicit mode or an approved plan is never replaced; under a risk rule it
                # must itself be permitted, installed and enabled. Nothing downgrades silently.
                fixed = not auto or plan is not None
                if allowed is not None and fixed and workflow not in allowed:
                    raise ValueError("workflow_not_allowed_by_risk_policy")
                if auto_intent in workflows.ALTERNATIVES or allowed is not None:
                    recommendation = workflows.pick(workflow_catalog(control, data), workflow,
                        () if fixed else workflows.ALTERNATIVES.get(auto_intent, ()), allowed)
                    if not recommendation["available"]:
                        if allowed is not None:
                            raise ValueError("required_workflow_unavailable")
                        raise dialogue.DialogueError("no_available_workflow_for_intent")
                    workflow = recommendation["workflow"]
                native_spec = {"project": args["job"], "requested_workflow": requested_workflow, "auto_intent": auto_intent, "task": task, "files": data["allowed_paths"],
                               "workflow": workflow, "plan": plan, "tools": workflows.tools_for(data, workflow),
                               "home": os.environ["HARNESS_OMO_HOME"], "binary": os.environ["HARNESS_OMO_BIN"]}
                if proposal:
                    native_spec["proposal_only"] = True
                if block_mcp:
                    if workflow not in {"direct", "goal"}:
                        # A risk rule may have selected another workflow; never dispatch it under this overlay.
                        raise ValueError("native_block_mcp_unsupported")
                    native_spec["native_block_mcp"] = True
                if allowed is not None:
                    # Bind replays to how the workflow was chosen, so an explicit request cannot
                    # reuse this request_id to attach to an automatically escalated run.
                    native_spec["auto_selected"] = auto
                if contract is not None:
                    native_spec["contract"] = contract
                if "worktree_binding" in data:
                    native_spec["worktree_binding"] = data["worktree_binding"]
                if interactive:
                    dialogue.initialize(staged)
                    native_spec.update(interactive=True, keep_open=keep_open)
                (staged / "native-task.json").write_text(json.dumps(native_spec))
                data["routes"] = [{"name": "omo-native-" + workflow, "argv": [
                    sys.executable, "-I", str(CONTROLLER / "native_task.py"), str(folder / "native-task.json")]}]
                if baseline is not None:
                    data["reviewer"] = {"name": "omo-diff-review", "argv": data["routes"][0]["argv"]}
                # Preserve one dispatch attempt unless the operator provisions this baseline for retries.
                # Never replay an interactive or existing-worktree workflow.
                retry_baseline = baseline is not None and not interactive and "worktree_binding" not in data
                data["max_attempts"] = native_attempts if retry_baseline else 1
            if "executor" in data:
                snapshot = staged / "executor-profile.json"
                snapshot.write_text(json.dumps({"executor": data["executor"], "allowed_paths": data["allowed_paths"]}))
                data["routes"] = [profiles.route(data["executor"], folder / snapshot.name)]
            commands = list(data["routes"])
            if "reviewer" in data:
                commands.append(data["reviewer"])
            for i, spec in enumerate(commands):
                argv = spec["argv"]
                if len(argv) >= 3 and argv[-2] == str(CONTROLLER / "worker.py"):
                    filename = f"worker-{i}.json"
                    (staged / filename).write_bytes(Path(argv[-1]).read_bytes())
                    argv[-1] = str(folder / filename)
            (staged / "job.json").write_text(json.dumps(data))
            staged.rename(folder)
        launch(folder)
    return folder


def workflow_catalog(control, project):
    if "executor" in project:
        raise ValueError("executor_registered_direct_only")
    with tempfile.TemporaryDirectory(dir=control) as tmp, Native(Path(tmp), binary=os.environ.get("HARNESS_OMO_BIN")) as rpc:
        commands = rpc.command("get_commands")["commands"]
    catalog = []
    for mode, purpose in workflows.GUIDE.items():
        installed = mode == "direct" or bool(workflows.command_row(commands, mode))
        try:
            workflows.tools_for(project, mode)
            enabled = project.get("allow_native_engineering") is True
        except ValueError:
            enabled = False
        catalog.append(dict(workflow=mode, use=purpose, installed=installed, enabled=enabled))
    return catalog


def handle_dialogue(control, name, args):
    required = {"omo_wait": set(), "omo_answer": {"question_id"},
                "omo_resume": {"turn_id", "message"}, "omo_finish": {"turn_id"}}[name]
    fields = set(args) - ({"timeout_seconds"} if name == "omo_wait" else set())
    if name == "omo_answer":
        fields -= {"answer", "answers"}
    if fields != required | {"run_id"}:
        raise dialogue.DialogueError("incorrect_dialogue_arguments")
    folder = control / "runs" / str(uuid.UUID(args["run_id"]))
    def snapshot():
        result = dict(run_id=folder.name, **summary(folder, include_pending=name == "omo_wait"))
        active = result["status"] in {"queued", "running"} and not (folder / "cancel").exists()
        return result, active
    if name == "omo_wait":
        seconds = args.get("timeout_seconds", 5)
        if type(seconds) is not int or not 0 <= seconds <= 20:
            raise dialogue.DialogueError("invalid_wait_timeout")
        end = time.monotonic() + seconds
        while True:
            result, active = snapshot()
            if result["pending"] or not active or time.monotonic() >= end:
                return result
            time.sleep(.12)
    if not (folder / "dialogue.sqlite").is_file():
        raise dialogue.DialogueError("run_has_no_dialogue")
    kind = "question" if name == "omo_answer" else "idle"
    slot = args["question_id" if kind == "question" else "turn_id"]
    if not isinstance(slot, str) or not re.fullmatch("[0-9a-f]{32}", slot):
        raise dialogue.DialogueError("invalid_dialogue_id")
    action = {"finish": True}
    if name == "omo_resume" or name == "omo_answer" and "answer" in args:
        key = "answer" if name == "omo_answer" else "message"
        message = args[key]
        if not isinstance(message, str) or not message.strip() or len(message.encode()) > 16000:
            raise dialogue.DialogueError("invalid_dialogue_message")
        action = {key: message}
    if name == "omo_answer":
        action.pop("finish", None)
        if "answers" in args:
            answers = args["answers"]
            if not isinstance(answers, dict) or not answers or len(json.dumps(answers)) > 32000:
                raise dialogue.DialogueError("invalid_question_answer")
            action["answers"] = answers
        if not action:
            raise dialogue.DialogueError("missing_question_answer")
    _, active = snapshot()
    delivery = dialogue.submit(folder, slot, kind, action, active)
    return {"run_id": folder.name, "id": slot, "delivery": delivery}


def call(control, name, args, *, selected=None):
    if name == "omo_execution_plan":
        if not isinstance(args, dict) or "operation" not in args or set(args) - {"operation", "use_selected_worktree"}:
            raise ValueError("invalid_execution_plan_request")
        use_selected = args.get("use_selected_worktree", False)
        current = None
        if use_selected is True and selected is not None:
            if binding(selected["root"]) != selected:
                raise ValueError("worktree_changed")
            if authorized(control, selected):
                current = selected
        return execution_plan.preview(args["operation"], use_selected_worktree=use_selected, selected=current)
    if selected:
        if binding(selected["root"]) != selected:
            raise ValueError("worktree_changed")
        control = scope_dir(control, selected["root"])
        control.mkdir(parents=True, mode=0o700, exist_ok=True)
        if name in {"omo_engineer", "omo_workflows"}:
            args = {"project": "current", **args}
        if name in {"job_start", "job_resume"}:
            raise ValueError("use_omo_engineer_in_worktree")
    if name == "omo_sessions":
        page = args.get("page", 1)
        prefix = args.get("prefix", "")
        if (set(args) - {"page", "prefix"} or type(page) is not int or page < 1 or not isinstance(prefix, str)
                or not re.fullmatch(r"[a-f0-9-]{0,36}", prefix)):
            raise ValueError("invalid_session_query")
        paths = []
        for spec in (control / "runs").glob(prefix + "*/native-task.json"):
            if not re.fullmatch(r"[a-f0-9-]{36}", spec.parent.name):
                continue
            if selected and json.loads(spec.read_text()).get("worktree_binding") != selected:
                continue
            paths.append((spec.stat().st_mtime_ns, spec.parent))
        paths.sort(reverse=True)
        rows = []
        for _, folder in paths[(page-1)*15:page*15]:
            state = summary(folder)
            rows.append({key:state.get(key) for key in ("status", "workflow", "progress", "project")} |
                        {"run_id": folder.name})
        return {"runs": rows, "total": len(paths), "page": page, "default_project": "current" if selected else None}
    if selected and "run_id" in args:
        spec = control / "runs" / str(uuid.UUID(args["run_id"])) / "native-task.json"
        if not spec.is_file() or json.loads(spec.read_text()).get("worktree_binding") != selected:
            raise ValueError("worktree_changed")
    if name not in TOOLS:
        raise ValueError("unknown tool")
    if name in {"omo_wait", "omo_answer", "omo_resume", "omo_finish"}:
        return handle_dialogue(control, name, args)
    if name == "omo_engineer":
        if set(args) - {"workflow", "plan", "intent", "keep_open"} != {"project", "task", "request_id"} or not args["request_id"]:
            raise ValueError("Expected project, task and stable request_id")
        task, contract = parse_task(args["task"])
        plan = args.get("plan")
        workflow = workflows.choose(args.get("workflow", "auto"), args.get("intent"), plan)
        keep_open = args.get("keep_open", args.get("intent") is not None or workflow in {"ulw-plan", "ulw-research"})
        if type(keep_open) is not bool:
            raise dialogue.DialogueError("invalid_keep_open")
        auto = args.get("workflow", "auto") == "auto"
        folder = start_job(control, {"job":args["project"], "request_id":args["request_id"]}, task, workflow, plan, keep_open,
                           args.get("intent") if auto else None,
                           selected=selected, contract=contract, auto=auto)
        return dict(run_id=folder.name, **summary(folder))
    field = TOOLS[name][1]
    supplied = set(args) - ({"request_id"} if name == "job_start" else set())
    if name == "omo_workflows":
        supplied.discard("intent")
    if supplied != ({field} if field else set()):
        raise ValueError("incorrect arguments")
    if name == "omo_workflows":
        project = read_job(control, args["project"], selected)
        catalog = workflow_catalog(control, project)
        result = {"project": args["project"], "workflows": catalog}
        if "intent" in args:
            result["recommendation"] = workflows.recommend(
                catalog, args["intent"], workflows.risk_allowed(project, project["allowed_paths"]))
        return result
    if name == "omo_health":
        with tempfile.TemporaryDirectory(dir=control) as tmp, Native(Path(tmp)) as rpc:
            state = rpc.command("get_state")
            return {"protocol": rpc.info["protocolVersion"], "engine": rpc.info.get("engineVersion"),
                    "streaming": state["isStreaming"]}
    if name == "job_start":
        folder = start_job(control, args)
    else:
        folder = control / "runs" / str(uuid.UUID(args["run_id"]))
        state = summary(folder)
        if name == "job_resume" and state["status"] in {"interrupted", "error"}:
            launch(folder)
        if name == "job_cancel" and state["status"] in {"queued", "running", "interrupted", "error"}:
            (folder / "cancel").touch()
            if (folder / "run/state.json").exists():
                loop.cancel(folder / "run")
            if not selected and state["status"] in {"interrupted", "error"}:
                launch(folder)
    if (folder / "cancel").exists() and not (folder / "run/state.json").exists():
        return {"run_id": folder.name, "status": "cancelling"}
    return dict(run_id=folder.name, **summary(folder))


def verified_run(control, selected, run_id):
    """Extension API: the verified outcome of an engineering run, or ValueError(no_verified_engineering_run)."""
    if not isinstance(run_id, str) or str(uuid.UUID(run_id)) != run_id:
        raise ValueError("invalid_run_id")
    if selected:
        if binding(selected["root"]) != selected:
            raise ValueError("worktree_changed")
        control = scope_dir(control, selected["root"])
    folder = control / "runs" / run_id
    if not (folder / "native-task.json").is_file() or (folder / "error").exists():
        raise ValueError("no_verified_engineering_run")
    state = loop.status(folder / "run")
    checks = state.get("checks", {})
    if state["status"] == "accepted" and re.fullmatch(r"[a-f0-9]{40,64}", state.get("commit") or ""):
        return {"run_id": run_id, "status": "accepted", "commit": state["commit"]}
    verified = {name.split("/")[0] for name, result in checks.items() if result == "pass"}
    substantive = sorted(verified.intersection({"go-build", "go-test", "dotnet-build", "dotnet-test"}))
    if state["status"] == "checked" and substantive:
        return {"run_id": run_id, "status": "checked", "checks": substantive}
    raise ValueError("no_verified_engineering_run")


def serve(control):
    # Freeze the authenticated session's workspace for the life of this stdio connection.
    cwd = Path.cwd().resolve()
    selected = session_binding(control, cwd)
    control.mkdir(mode=0o700, parents=True, exist_ok=True)
    initialized = False
    for line in sys.stdin:
        ident = None
        try:
            msg = json.loads(line)
            ident = msg.get("id")
            if ident is None:
                continue
            method = msg["method"]
            params = msg.get("params", {})
            if method == "initialize":
                initialized = True
                version = params.get("protocolVersion")
                result = {"protocolVersion": version if version in {"2025-11-25","2025-06-18","2025-03-26","2024-11-05"} else "2025-11-25",
                          "capabilities": {"tools": {}}, "serverInfo": {"name": "axiom", "version": __version__}}
            elif method == "ping":
                result = {}
            elif not initialized:
                raise ValueError("initialize first")
            elif method == "tools/list":
                result = {"tools": [{"name": key, "description": desc, "inputSchema": {
                    "type": "object", "properties": ({"job": {"type":"string"}, "request_id": {"type":"string",
                        "description":"Stable submission key, e.g. the Hermes Kanban card id."}}
                        if key == "job_start" else {field: {"type": "string"}} if field else {}),
                    "required": [field] if field else [], "additionalProperties": False}}
                    for key, (desc, field) in TOOLS.items()]}
                for item in result["tools"]:
                    if item["name"] in ("job_status", "omo_workflows", "omo_wait", "omo_sessions", "omo_execution_plan"):
                        item["annotations"] = {"readOnlyHint": True}
                    schema = item["inputSchema"]
                    intent = {"type":"string", "enum": list(workflows.INTENTS),
                              "description":"Classify the requested outcome. An explicitly named workflow takes priority."}
                    if item["name"] == "omo_execution_plan":
                        schema["properties"]["operation"]["enum"] = list(execution_plan.OPERATIONS)
                        schema["properties"]["use_selected_worktree"] = {
                            "type": "boolean", "default": False,
                            "description": "True only when the user explicitly requested the selected, authorized worktree."}
                    if item["name"] == "omo_sessions":
                        schema["properties"].update(page={"type":"integer","minimum":1}, prefix={"type":"string"})
                    if item["name"] == "omo_workflows":
                        schema["properties"]["intent"] = intent
                    if item["name"] == "omo_wait":
                        schema["properties"]["timeout_seconds"] = {"type":"integer", "minimum":0, "maximum":20}
                    for field_name in {"omo_answer": ("question_id",), "omo_resume": ("turn_id","message"),
                                       "omo_finish": ("turn_id",)}.get(item["name"], ()):
                        schema["properties"][field_name] = {"type":"string"}
                        schema["required"].append(field_name)
                    if item["name"] == "omo_answer":
                        schema["properties"].update(answer={"type":"string", "description":"Human reply or comment."},
                            answers={"type":"object", "description":"Per question item ID, use {selected: [option labels], text?: string}."})
                        schema["anyOf"] = [{"required":["answer"]}, {"required":["answers"]}]
                    if item["name"] == "omo_engineer":
                        item["inputSchema"] = {"type": "object", "additionalProperties": False,
                            "required": ["project", "task", "request_id"], "properties": {
                                key: {"type":"string"} for key in ("project","task","request_id")}}
                        item["inputSchema"]["properties"].update(
                            task=TASK_SCHEMA,
                            workflow={"type":"string", "enum":["auto", *workflows.GUIDE], "default":"auto"},
                            intent=intent, keep_open={"type":"boolean", "description":"Offer resume or finish at each settled turn until the step deadline. Defaults on when intent is supplied or the mode is planning or research."},
                            plan={"type":"string", "description":"Approved plan basename, required only for ulw-execute."})
                if selected:
                    result["tools"] = [t for t in result["tools"] if t["name"] not in {"job_start","job_resume"}]
                    for item in result["tools"]:
                        schema = item["inputSchema"]
                        if "project" in schema["properties"]:
                            schema["required"].remove("project")
                            schema["properties"]["project"] = {"type":"string","enum":["current"],"default":"current"}
                            item["description"] += " Use current for this existing working copy; edits are in place."
                            if item["name"] == "omo_engineer":
                                schema["properties"]["task"] = {"type": "string", "minLength": 1}
                        if item["name"] == "job_cancel":
                            item["description"] = "Stop execution in the active worktree. Existing edits stay on disk."
                        if item["name"] == "omo_finish":
                            item["description"] = "Run external worktree checks and leave all edits on the task branch."
            elif method == "tools/call":
                try:
                    value = call(control, params["name"], params.get("arguments", {}), selected=selected)
                    result = {"content": [{"type": "text", "text": json.dumps(value)}]}
                except Exception as error:
                    code = str(error) if isinstance(error, ValueError) and re.fullmatch("[a-z_]{1,64}", str(error)) else type(error).__name__
                    result = {"isError": True, "content": [{"type":"text", "text":code}]}
            else:
                print(json.dumps({"jsonrpc":"2.0","id":ident,"error":{"code":-32601,"message":"Unknown method"}}), flush=True)
                continue
            response = {"result": result}
        except (ValueError, AttributeError, KeyError, TypeError):
            response = {"error": {"code": -32600, "message": "Invalid request"}}
        print(json.dumps({"jsonrpc":"2.0", "id":ident, **response}), flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[2:] == ["--run"]:
        child(Path(sys.argv[1]))
    elif len(sys.argv) >= 4 and sys.argv[2] == "--call":
        control = Path(sys.argv[1]).resolve()
        control.mkdir(mode=0o700, parents=True, exist_ok=True)
        name = sys.argv[3]
        if name not in TOOLS:
            sys.exit("Unknown tool")
        field = TOOLS[name][1]
        fields = ["project", "request_id", "task"] if name == "omo_engineer" else ([field] if field else [])
        if name in ("omo_resume", "omo_answer", "omo_finish"):
            fields += {"omo_resume": ["turn_id", "message"], "omo_answer": ["question_id", "answer"],
                       "omo_finish": ["turn_id"]}[name]
        if name == "omo_workflows" and len(sys.argv[4:]) == 2:
            fields.append("intent")
        if name == "omo_engineer" and len(sys.argv[4:]) > len(fields):
            fields += ["workflow", "plan"][:len(sys.argv[4:]) - len(fields)]
        if len(sys.argv[4:]) != len(fields):
            sys.exit("Expected " + (" ".join(fields) or "no arguments"))
        if name == "omo_engineer" or (name == "job_start" and read_job(control, sys.argv[4]).get("native_baseline_task") is not None):
            import shutil
            binary = shutil.which("omo")
            if not binary:
                sys.exit("Missing OmO executable")
            os.environ.setdefault("HARNESS_OMO_BIN", binary)
            os.environ.setdefault("HARNESS_OMO_HOME", str(Path.home()))
        print(json.dumps(call(control, name, dict(zip(fields, sys.argv[4:]))), indent=2))
    else:
        serve(Path(sys.argv[1]).resolve())
