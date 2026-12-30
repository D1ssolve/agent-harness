"""Opt-in next-request admission limit for a single Hermes omo-native profile."""
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3


class HermesBudgetStop(RuntimeError):
    """A configured Hermes profile must not send another OmO request."""


class HermesBudget:
    def __init__(self, path, limit):
        self.path, self.limit = path, limit

    @classmethod
    def configured(cls):
        raw = os.environ.get("COMMITVERDICT_HERMES_TOKEN_BUDGET")
        if raw is None:
            return None
        home = os.environ.get("HERMES_HOME")
        if not re.fullmatch(r"[0-9]{1,15}", raw) or not home or not Path(home).is_absolute():
            raise HermesBudgetStop("hermes_budget_invalid_configuration")
        return cls(Path(home) / "omo-sessions" / "provider-budget.sqlite3", int(raw))

    def _connect(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        os.close(fd)
        return sqlite3.connect(self.path, timeout=1)

    def admit(self):
        # Durable reservation before the RPC. A concurrent call or process crash
        # must not be treated as confirmed zero spend.
        try:
            with closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS budget("
                           "id INTEGER PRIMARY KEY CHECK(id=1), spent INTEGER NOT NULL, "
                           "pending INTEGER NOT NULL, unknown INTEGER NOT NULL)")
                db.execute("INSERT OR IGNORE INTO budget VALUES(1,0,0,0)")
                db.execute("CREATE TABLE IF NOT EXISTS budget_setting("
                           "id INTEGER PRIMARY KEY CHECK(id=1), threshold INTEGER NOT NULL)")
                db.execute("INSERT OR IGNORE INTO budget_setting VALUES(1,?)", (self.limit,))
                if db.execute("SELECT threshold FROM budget_setting WHERE id=1").fetchone() != (self.limit,):
                    raise HermesBudgetStop("hermes_budget_limit_mismatch")
                spent, pending, unknown = db.execute(
                    "SELECT spent,pending,unknown FROM budget WHERE id=1").fetchone()
                if unknown or pending:
                    raise HermesBudgetStop("hermes_budget_usage_unknown")
                if spent >= self.limit:
                    raise HermesBudgetStop("hermes_budget_exhausted")
                db.execute("UPDATE budget SET pending=1 WHERE id=1")
        except (OSError, sqlite3.Error):
            raise HermesBudgetStop("hermes_budget_unavailable") from None

    def settle(self, total):
        measured = type(total) is int and 0 <= total < 10**15
        try:
            with closing(self._connect()) as db, db:
                result = db.execute("UPDATE budget SET pending=0, spent=spent + ?, unknown=? "
                                    "WHERE id=1 AND pending=1",
                                    (total if measured else 0, int(not measured)))
                if result.rowcount != 1:
                    raise HermesBudgetStop("hermes_budget_unavailable")
        except (OSError, sqlite3.Error):
            raise HermesBudgetStop("hermes_budget_unavailable") from None
