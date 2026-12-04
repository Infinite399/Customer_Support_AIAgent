"""Load and save the one session row chat and voice share.

The row shape is the session object in AGENT.md. The in-memory store is the default
until DATABASE_URL points at a reachable Postgres.
"""

from __future__ import annotations

import os
import threading
import uuid
from copy import deepcopy
from typing import Protocol

from api.graph.state import new_session


class SessionStore(Protocol):
    def create(self, *, channel: str = "chat") -> dict:
        """Create an empty session and return it."""

    def get(self, session_id: str) -> dict | None:
        """Return a copy of the session, or None when the id is unknown."""

    def save(self, session: dict) -> None:
        """Replace the stored session."""

    def save_trace(self, trace: dict) -> None:
        """Store one turn trace for the drawer."""


class MemorySessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, dict] = {}
        self._traces: dict[str, list[dict]] = {}
        self._lock = threading.Lock()

    def create(self, *, channel: str = "chat") -> dict:
        session = new_session(str(uuid.uuid4()), channel=channel)
        with self._lock:
            self._sessions[session["session_id"]] = deepcopy(session)
            self._traces[session["session_id"]] = []
        return deepcopy(session)

    def get(self, session_id: str) -> dict | None:
        with self._lock:
            session = self._sessions.get(session_id)
            return deepcopy(session) if session is not None else None

    def save(self, session: dict) -> None:
        with self._lock:
            if session["session_id"] not in self._sessions:
                raise KeyError(session["session_id"])
            self._sessions[session["session_id"]] = deepcopy(session)

    def save_trace(self, trace: dict) -> None:
        with self._lock:
            self._traces.setdefault(trace["session_id"], []).append(deepcopy(trace))


class PostgresSessionStore:
    """JSON session and trace rows. Schema is created on first use."""

    def __init__(self, database_url: str) -> None:
        self.url = database_url

    def ensure_schema(self) -> None:
        import psycopg

        statements = [
            """
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                data JSONB NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS traces (
                trace_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                turn_id TEXT NOT NULL,
                data JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """,
        ]
        with psycopg.connect(self.url, connect_timeout=3) as conn:
            for statement in statements:
                conn.execute(statement)
            conn.commit()

    def create(self, *, channel: str = "chat") -> dict:
        session = new_session(str(uuid.uuid4()), channel=channel)
        self.save(session, upsert=True)
        return session

    def get(self, session_id: str) -> dict | None:
        import psycopg

        with psycopg.connect(self.url, connect_timeout=3) as conn:
            row = conn.execute("SELECT data FROM sessions WHERE session_id = %s", (session_id,)).fetchone()
        if row is None:
            return None
        return row[0]

    def save(self, session: dict, upsert: bool = False) -> None:
        import psycopg
        from psycopg.types.json import Json

        with psycopg.connect(self.url, connect_timeout=3) as conn:
            if upsert:
                conn.execute(
                    """
                    INSERT INTO sessions (session_id, data)
                    VALUES (%s, %s)
                    ON CONFLICT (session_id) DO UPDATE SET data = EXCLUDED.data, updated_at = now()
                    """,
                    (session["session_id"], Json(session)),
                )
            else:
                updated = conn.execute(
                    "UPDATE sessions SET data = %s, updated_at = now() WHERE session_id = %s",
                    (Json(session), session["session_id"]),
                )
                if updated.rowcount == 0:
                    raise KeyError(session["session_id"])
            conn.commit()

    def save_trace(self, trace: dict) -> None:
        import psycopg
        from psycopg.types.json import Json

        with psycopg.connect(self.url, connect_timeout=3) as conn:
            conn.execute(
                """
                INSERT INTO traces (trace_id, session_id, turn_id, data)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (trace_id) DO UPDATE SET data = EXCLUDED.data
                """,
                (trace["trace_id"], trace["session_id"], trace["turn_id"], Json(trace)),
            )
            conn.commit()


def store_from_env() -> SessionStore:
    """Use Postgres when DATABASE_URL is set and reachable. Otherwise keep sessions in memory.

    The connect attempt is capped so a slow database cannot stop the process from
    opening its port. Railway treats a process that never listens as a failed deploy.
    """
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        return MemorySessionStore()
    from concurrent.futures import ThreadPoolExecutor
    from concurrent.futures import TimeoutError as FutureTimeout

    def connect() -> PostgresSessionStore:
        store = PostgresSessionStore(url)
        store.ensure_schema()
        return store

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(connect).result(timeout=5)
    except (Exception, FutureTimeout) as exc:
        print(f"NORTHSTAR_DB=memory reason={exc.__class__.__name__}", flush=True)
        return MemorySessionStore()
