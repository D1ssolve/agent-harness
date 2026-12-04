"""Private per-run handoff between MCP and the single native RPC worker."""
import json
import os
import tempfile
import sqlite3
import time
import uuid
from contextlib import closing


class DialogueError(ValueError):
    pass


def connect(folder):
    db = sqlite3.connect(folder / "dialogue.sqlite", timeout=2)
    db.row_factory = sqlite3.Row
    return db


def initialize(folder):
    with closing(connect(folder)) as db, db:
        db.execute("""CREATE TABLE slots (
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
            deadline REAL NOT NULL, action TEXT, state TEXT NOT NULL DEFAULT 'open')""")


def offer(folder, key, kind, payload, deadline):
    with closing(connect(folder)) as db, db:
        db.execute("INSERT INTO slots(id,kind,payload,deadline) VALUES(?,?,?,?)",
                   (key, kind, json.dumps(payload, ensure_ascii=False), deadline))


def pending(folder):
    with closing(connect(folder)) as db:
        return [dict(id=r["id"], kind=r["kind"], deadline=r["deadline"], **json.loads(r["payload"]))
                for r in db.execute("SELECT * FROM slots WHERE state='open' AND deadline>? ORDER BY rowid",
                                    (time.time(),))]


def submit(folder, key, kind, action, active):
    encoded = json.dumps(action, sort_keys=True, ensure_ascii=False)
    with closing(connect(folder)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM slots WHERE id=? AND kind=?", (key, kind)).fetchone()
        if not row:
            raise DialogueError("unknown_dialogue_id")
        if row["action"] is not None:
            if row["action"] != encoded:
                raise DialogueError("dialogue_already_answered")
            if not active or time.time() >= row["deadline"]:
                return {"queued": "closed", "dispatching": "unconfirmed"}.get(row["state"], row["state"])
            return row["state"]
        if not active or row["state"] != "open" or time.time() >= row["deadline"]:
            raise DialogueError("dialogue_closed")
        if kind == "idle" and "message" in action and json.loads(row["payload"]).get("can_resume") is False:
            raise DialogueError("native_turn_budget")
        if kind == "question" and "answers" in action:
            questions = {q["id"]: q for q in json.loads(row["payload"])["questions"]}
            for qid, entry in action["answers"].items():
                if qid not in questions or not isinstance(entry, dict) or set(entry) - {"selected", "text"}:
                    raise DialogueError("invalid_question_answer")
                selected = entry.get("selected")
                options = [o["label"] for o in questions[qid]["options"]]
                if (not isinstance(selected, list) or any(v not in options for v in selected)
                        or len(set(selected)) != len(selected)
                        or (len(selected) > 1 and not questions[qid]["multiSelect"])
                        or not isinstance(entry.get("text", ""), str)
                        or not (selected or entry.get("text", "").strip())):
                    raise DialogueError("invalid_question_answer")
        db.execute("UPDATE slots SET action=?, state='queued' WHERE id=?", (encoded, key))
        return "queued"


def take(folder, key):
    with closing(connect(folder)) as db, db:
        row = db.execute("UPDATE slots SET state='dispatching' WHERE id=? AND state='queued' "
                         "AND deadline>? RETURNING action", (key, time.time())).fetchone()
        return json.loads(row[0]) if row else None


def mark(folder, key, state):
    with closing(connect(folder)) as db, db:
        db.execute("UPDATE slots SET state=? WHERE id=?", (state, key))


def question_payload(frame):
    rows = frame.get("questions")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 32 or len(json.dumps(rows)) > 64000:
        raise DialogueError("invalid_native_question")
    questions = []
    for row in rows:
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k] for k in ("id", "question")):
            raise DialogueError("invalid_native_question")
        options = row.get("options", [])
        if not isinstance(options, list) or any(not isinstance(o, dict) or not isinstance(o.get("label"), str)
                                                for o in options):
            raise DialogueError("invalid_native_options")
        questions.append({"id": row["id"], "question": row["question"], "header": row.get("header", ""),
                          "options": [{k: o[k] for k in ("label", "description") if k in o} for o in options],
                          "multiSelect": row.get("multiSelect") is True})
    return {"questions": questions}


def new_id():
    return uuid.uuid4().hex


def record_event(folder, kind, tool):
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as stream:
        json.dump(dict(time=time.time(), kind=kind, tool=tool), stream)
    os.replace(stream.name, folder / "activity.json")


def progress(folder, state, slots=None):
    try:
        event = json.loads((folder / "activity.json").read_text())
    except FileNotFoundError:
        event = {"kind": "created", "time": (folder / "native-task.json").stat().st_mtime, "tool": None}
    stage = next(iter(reversed(state.get("events", []))), {})
    if stage.get("time", 0) > event["time"]:
        event = {"kind": stage["stage"], "time": stage["time"], "tool": None}
    age = max(0, int(time.time() - event["time"]))
    running = state["status"] in {"running", "queued"} and not (folder / "cancel").exists()
    if slots is None:
        slots = pending(folder) if running and (folder / "dialogue.sqlite").exists() else []
    waiting = slots[0]["kind"] if slots else None
    return dict(last_event_kind=event["kind"], last_event_tool=event["tool"],
                seconds_since_last_event=age, waiting=waiting,
                stalled=bool(running and not waiting and age >= 180 and stage.get("stage") == "executor"
                             and (folder / "dialogue.sqlite").exists()))
