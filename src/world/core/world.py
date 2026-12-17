"""A World is a directory holding one company's full state.

    <world>/
      world.db        SQLite: every app's tables, the clock, the event log
      git/<owner>/<repo>.git   bare repos backing the simulated GitHub
      meta.json       name, agent identity, created_at

A run gets its own copy of the directory (``World.fork``), so every attempt
starts from the same state and can be diffed against it afterwards.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

CORE_SCHEMA = """
CREATE TABLE IF NOT EXISTS clock (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    now TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    source TEXT NOT NULL,          -- app that produced it: github, slack, ...
    trigger_slug TEXT NOT NULL,    -- Composio trigger type, e.g. GITHUB_PULL_REQUEST_EVENT
    actor TEXT,                    -- login of whoever caused it
    scope TEXT NOT NULL DEFAULT '{}', -- JSON routing keys: owner, repo, issue_number, ...
    payload TEXT NOT NULL,         -- JSON, shaped like the Composio trigger payload
    delivered_at TEXT              -- set once pushed to the agent's webhook
);
-- Every tool call made against the world, by anyone: the grader's raw trace.
CREATE TABLE IF NOT EXISTS tool_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    log_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    slug TEXT NOT NULL,
    arguments TEXT NOT NULL,
    successful INTEGER NOT NULL,
    error TEXT
);
CREATE TABLE IF NOT EXISTS webhook_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL UNIQUE,
    user_id TEXT NOT NULL DEFAULT 'default'
);
-- Which subscriber already has which event, so one unreachable URL neither blocks nor
-- re-sends to the others. An event is delivered_at once every subscriber has it.
CREATE TABLE IF NOT EXISTS webhook_deliveries (
    subscription_id INTEGER NOT NULL,
    event_id INTEGER NOT NULL,
    PRIMARY KEY (subscription_id, event_id)
);
"""


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


class World:
    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()
        if not (self.root / "world.db").exists():
            raise FileNotFoundError(f"no world at {self.root}")
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.root / "world.db", check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._ensure_schemas()

    # ---- lifecycle -------------------------------------------------------

    @classmethod
    def create(
        cls,
        root: Path | str,
        *,
        name: str,
        start: datetime,
        agent_login: str = "glicko-bot",
    ) -> "World":
        root = Path(root).resolve()
        if root.exists() and any(root.iterdir()):
            raise FileExistsError(f"{root} is not empty")
        (root / "git").mkdir(parents=True, exist_ok=True)
        meta = {"name": name, "agent_login": agent_login, "created_at": iso(start)}
        (root / "meta.json").write_text(json.dumps(meta, indent=2))
        conn = sqlite3.connect(root / "world.db")
        conn.executescript(CORE_SCHEMA)
        conn.execute("INSERT INTO clock (id, now) VALUES (1, ?)", (iso(start),))
        conn.commit()
        conn.close()
        return cls(root)

    def fork(self, dst: Path | str) -> "World":
        """Copy this world to ``dst`` (a fresh directory) and open the copy."""
        dst = Path(dst).resolve()
        if dst.exists():
            raise FileExistsError(dst)
        with self._lock:
            # sqlite backup API gives a consistent snapshot even while serving.
            dst.mkdir(parents=True)
            shutil.copytree(self.root / "git", dst / "git", symlinks=True)
            shutil.copy2(self.root / "meta.json", dst / "meta.json")
            out = sqlite3.connect(dst / "world.db")
            self._conn.backup(out)
            out.close()
        return World(dst)

    def close(self) -> None:
        self._conn.close()

    @property
    def meta(self) -> dict[str, Any]:
        return json.loads((self.root / "meta.json").read_text())

    def update_meta(self, **kv: Any) -> None:
        (self.root / "meta.json").write_text(json.dumps({**self.meta, **kv}, indent=2))

    @property
    def history_last_event(self) -> int:
        """Events up to this id are the built history; later ones happened in a run."""
        return int(self.meta.get("history_last_event", 0))

    @property
    def agent_login(self) -> str:
        return self.meta["agent_login"]

    def git_dir(self) -> Path:
        return self.root / "git"

    # ---- db --------------------------------------------------------------

    def _ensure_schemas(self) -> None:
        # Apps register their schema here so any world opens with every table.
        from world.apps.github.schema import SCHEMA as GITHUB_SCHEMA
        from world.apps.slack.schema import SCHEMA as SLACK_SCHEMA

        with self._lock:
            self._conn.executescript(CORE_SCHEMA + GITHUB_SCHEMA + SLACK_SCHEMA)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Serialized transaction. Nested use joins the outer transaction."""
        with self._lock:
            if self._conn.in_transaction:
                yield self._conn
                return
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    # ---- clock -----------------------------------------------------------

    def now(self) -> datetime:
        return parse_iso(self.query_one("SELECT now FROM clock WHERE id = 1")["now"])

    def now_iso(self) -> str:
        return iso(self.now())

    def set_time(self, t: datetime) -> None:
        with self.tx() as c:
            c.execute("UPDATE clock SET now = ? WHERE id = 1", (iso(t),))

    def advance(self, delta: timedelta) -> datetime:
        if delta < timedelta(0):
            raise ValueError("the clock only moves forward; use set_time to rewind")
        t = self.now() + delta
        self.set_time(t)
        return t

    # ---- events ----------------------------------------------------------

    def emit(
        self,
        source: str,
        trigger_slug: str,
        payload: dict,
        actor: str | None,
        scope: dict | None = None,
    ) -> int:
        with self.tx() as c:
            cur = c.execute(
                "INSERT INTO events (ts, source, trigger_slug, actor, scope, payload)"
                " VALUES (?,?,?,?,?,?)",
                (
                    self.now_iso(),
                    source,
                    trigger_slug,
                    actor,
                    json.dumps(scope or {}),
                    json.dumps(payload),
                ),
            )
            return cur.lastrowid

    def events(self, since_id: int = 0, undelivered_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM events WHERE id > ?"
        if undelivered_only:
            sql += " AND delivered_at IS NULL"
        rows = self.query(sql + " ORDER BY id", (since_id,))
        return [
            {**dict(r), "scope": json.loads(r["scope"]), "payload": json.loads(r["payload"])}
            for r in rows
        ]

    def mark_delivered(self, event_id: int) -> None:
        with self.tx() as c:
            c.execute("UPDATE events SET delivered_at = ? WHERE id = ?", (self.now_iso(), event_id))
