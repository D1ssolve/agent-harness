"""Manual OmO controls through Hermes' existing scoped and approval-gated MCP client."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
import uuid


HELP = """/omo list [страница]
/omo status [ID]
/omo resume ID [сообщение]
/omo finish [ID]
/omo_new [--project ИМЯ] [--workflow РЕЖИМ] [--plan ИМЯ] задача
/omo_new без задачи закрывает выбранную сессию. Укажите номер из последнего списка или уникальное начало ID."""


def line(row):
    fields = [row["run_id"], *([row["project"]] if row.get("project") else []), row.get("workflow", ""), row["status"]]
    progress = row.get("progress") or {}
    if progress:
        event = progress["last_event_kind"]
        if progress.get("last_event_tool"):
            event += " " + progress["last_event_tool"]
        fields.append(f"{event}, {progress['seconds_since_last_event']} с назад")
        if progress["waiting"]:
            fields.append("ждёт ответа" if progress["waiting"] == "question" else "ждёт продолжения")
        elif progress["stalled"]:
            fields.append("возможное зависание")
    return " · ".join(fields)


def handle(call, selection, command, raw):
    def selected():
        try:
            return selection.read_text().strip()
        except FileNotFoundError:
            return ""

    def store(path, value):
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
            f.write(value)
        os.replace(f.name, path)

    def resolve(ident):
        if ident.isascii() and ident.isdigit() and len(ident) < 7:
            try:
                ident = json.loads(selection.with_suffix(".list").read_text())[ident]
            except (FileNotFoundError, KeyError):
                raise ValueError("Выберите номер из последнего /omo list этого чата.") from None
        if not re.fullmatch(r"[a-f0-9-]{1,36}", ident):
            raise ValueError("Укажите ID сессии из /omo list.")
        found = call("omo_sessions", {"prefix": ident})
        if found["total"] != 1:
            raise ValueError("Укажите уникальный ID сессии из /omo list.")
        return found["runs"][0]["run_id"]

    raw = raw.strip()
    if command == "omo_new":
        if not raw:
            ident = selected()
            if ident:
                state = call("job_status", {"run_id": resolve(ident)})
                if state["status"] in {"queued", "running", "interrupted"}:
                    call("job_cancel", {"run_id": ident})
                store(selection, "")
            return "Выбор очищен. Для нового запуска: /omo_new [--project ИМЯ] задача."
        options = {}
        while raw.startswith("--"):
            parts = raw.split(None, 2)
            if len(parts) != 3 or parts[0] not in {"--project", "--workflow", "--plan"}:
                return HELP
            options[parts[0][2:]], raw = parts[1:]
        listing = call("omo_sessions", {})
        project = options.pop("project", listing["default_project"])
        if not project:
            return "Укажите зарегистрированный проект: /omo_new --project ИМЯ задача."
        if project == "current" and any(r["status"] in {"queued", "running"} for r in listing["runs"]):
            return "В worktree уже есть активная задача. Откройте /omo list и продолжите или закройте нужную сессию."
        result = call("omo_engineer", dict(project=project, task=raw, request_id=uuid.uuid4().hex,
                                           keep_open=True, **options))
        store(selection, result["run_id"])
        return line(result)

    parts = raw.split(None, 1)
    verb = parts[0] if parts else "status"
    tail = parts[1] if len(parts) == 2 else ""
    if verb == "list":
        if tail and (not tail.isascii() or not tail.isdigit() or len(tail) > 8):
            return HELP
        listing = call("omo_sessions", {"page": int(tail or 1)})
        start = (listing["page"] - 1) * 15 + 1
        rows = list(enumerate(listing["runs"], start=start))
        store(selection.with_suffix(".list"), json.dumps({n:r["run_id"] for n, r in rows}))
        return "\n".join([f"Сессии OmO · {listing['total']} · страница {listing['page']}",
                          *(f"{n}. {line(row)}" for n, row in rows)])
    if verb not in {"status", "resume", "finish"}:
        return HELP
    args = tail.split(None, 1)
    if len(args) == 2 and verb != "resume":
        return HELP
    ident = resolve(args[0] if args else selected())
    state = call("omo_wait", {"run_id": ident, "timeout_seconds": 0})
    if verb == "resume":
        store(selection, ident)
    slots = state.get("pending", [])
    if verb == "status" or (verb == "resume" and len(args) < 2):
        details = []
        for slot in slots:
            if slot["kind"] == "question":
                details.extend(q["question"] for q in slot["questions"])
            else:
                details.append(slot.get("text", "")[:1200])
        return "\n".join([line(state), *details])
    if len(slots) != 1 or slots[0]["kind"] != "idle":
        return line(state) + "\nПродолжение и завершение доступны на паузе idle."
    action = {"run_id": ident, "turn_id": slots[0]["id"]}
    if verb == "resume":
        action["message"] = args[1]
    result = call("omo_" + verb, action)
    return f"{ident} · {result['delivery']}"


def register(ctx):
    def dispatch(command, raw, session_id, platform):
        if platform not in {"cli", "tui", "desktop"} or not session_id:
            return "Управление сессиями доступно из локального терминала Hermes."
        from agent.runtime_cwd import resolve_agent_cwd
        from hermes_constants import get_hermes_home
        key = sha256((session_id + "\0" + str(resolve_agent_cwd())).encode()).hexdigest()
        path = Path(get_hermes_home()) / "omo-sessions" / key
        def call(name, args):
            from tools.mcp.discovery import discover_mcp_tools
            discover_mcp_tools(["engineering"])
            result = ctx.call_mcp("engineering", name, args)
            if not result.get("ok") or result.get("truncated"):
                raise ValueError(str(result.get("error", "Неполный ответ engineering MCP.")))
            value = result.get("result")
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError:
                    raise ValueError(value[:400]) from None
            if not isinstance(value, dict):
                raise ValueError("Неожиданный ответ engineering MCP.")
            return value
        try:
            return handle(call, path, command, raw)
        except (ValueError, PermissionError) as error:
            return str(error)

    def omo(raw, *, session_id="", platform=""):
        return dispatch("omo", raw, session_id, platform)

    def new(raw, *, session_id="", platform=""):
        return dispatch("omo_new", raw, session_id, platform)

    ctx.register_command("omo", omo, "Управление сессиями OmO", "list|status|resume|finish", busy_policy="dispatch")
    ctx.register_command("omo_new", new, "Новая инженерная сессия OmO", "[--project ИМЯ] задача")
