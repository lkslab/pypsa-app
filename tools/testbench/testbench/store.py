"""SQLite span store: one file, one `spans` table, ids denormalized per trace.

The app opens exactly one `turn` span per trace, so trace id and turn are the
same thing: a trace's other spans carry no session/message id of their own
and get them copied from that trace's `turn` row, either immediately (the
`turn` row already exists) or once it arrives (a later `ingest` backfills
every row still unattributed for that trace).
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from typing import TYPE_CHECKING

from testbench.otlp import SpanRecord

if TYPE_CHECKING:
    from pathlib import Path

TURN_SPAN_NAME = "turn"
ATTR_SESSION_ID = "pypsa_app.session_id"
ATTR_MESSAGE_ID = "pypsa_app.message_id"

_MEMORY_PATH = ":memory:"
# Ids per DELETE, under sqlite's bound-parameter limit (two uses per id).
_DELETE_BATCH = 400

_COLUMNS = (
    "span_id, trace_id, parent_span_id, name, kind, status_code, status_message, "
    "start_ns, end_ns, attributes, resource, scope, session_id, message_id, received_ns"
)
# Every query below interpolates only `_COLUMNS`, this module's own static
# column list, never caller-supplied data - not the sqlite string-building
# footgun S608 is watching for.
_INSERT_SQL = (
    f"INSERT OR IGNORE INTO spans ({_COLUMNS}) "  # noqa: S608
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)"
)
_SELECT_BY_TRACE_SQL = (
    f"SELECT {_COLUMNS} FROM spans WHERE trace_id = ? ORDER BY start_ns"  # noqa: S608
)
_SELECT_BY_MESSAGE_SQL = (
    f"SELECT {_COLUMNS} FROM spans "  # noqa: S608
    "WHERE session_id = ? AND message_id = ? ORDER BY start_ns"
)
_SELECT_BY_SPAN_SQL = f"SELECT {_COLUMNS} FROM spans WHERE span_id = ?"  # noqa: S608
_SELECT_TURNS_SQL = f"SELECT {_COLUMNS} FROM spans WHERE name = ? ORDER BY start_ns"  # noqa: S608
_SELECT_TURNS_FOR_SESSION_SQL = (
    f"SELECT {_COLUMNS} FROM spans "  # noqa: S608
    "WHERE name = ? AND session_id = ? ORDER BY start_ns"
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS spans (
  span_id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, parent_span_id TEXT,
  name TEXT NOT NULL, kind INTEGER NOT NULL, status_code INTEGER NOT NULL,
  status_message TEXT, start_ns INTEGER NOT NULL, end_ns INTEGER NOT NULL,
  attributes TEXT NOT NULL, resource TEXT NOT NULL, scope TEXT,
  session_id TEXT, message_id TEXT, received_ns INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS spans_trace ON spans(trace_id);
CREATE INDEX IF NOT EXISTS spans_session ON spans(session_id, start_ns);
CREATE INDEX IF NOT EXISTS spans_message ON spans(session_id, message_id);
"""


def _row_to_record(row: sqlite3.Row) -> SpanRecord:
    return SpanRecord(
        span_id=row["span_id"],
        trace_id=row["trace_id"],
        parent_span_id=row["parent_span_id"],
        name=row["name"],
        kind=row["kind"],
        status_code=row["status_code"],
        status_message=row["status_message"],
        start_ns=row["start_ns"],
        end_ns=row["end_ns"],
        attributes=json.loads(row["attributes"]),
        resource=json.loads(row["resource"]),
        scope=row["scope"],
        session_id=row["session_id"],
        message_id=row["message_id"],
    )


class SpanStore:
    """The receiver's single SQLite file: one row per span, WAL, thread-safe.

    Opened with `check_same_thread=False` since FastAPI's sync routes run in
    its threadpool; every method holds one lock so those threads share the
    connection safely.
    """

    def __init__(self, path: Path) -> None:
        if str(path) != _MEMORY_PATH:
            path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def ping(self) -> None:
        """Run `SELECT 1`; raises `sqlite3.Error` when the store is unusable."""
        with self._lock:
            self._conn.execute("SELECT 1").fetchone()

    def ingest(self, spans: list[SpanRecord]) -> list[SpanRecord]:
        """Insert `spans`, denormalize session/message ids, return attributed rows.

        One transaction: every span is inserted (`INSERT OR IGNORE` on
        `span_id`, so a re-posted span is a no-op); each newly inserted `turn`
        row then backfills every unattributed row of its trace (itself
        included), and every other newly inserted row copies its trace's
        `turn` row's ids when one is already known. Returns every row whose
        `session_id` went from unset to set by this call - fresh rows
        attributed immediately, plus older rows backfilled once their trace's
        `turn` arrived - with ids filled in.
        """
        with self._lock:
            conn = self._conn
            try:
                new_span_ids = self._insert_spans(conn, spans)
                attributed_ids = self._attribute_turns(conn, spans, new_span_ids)
                attributed_ids |= self._attribute_children(conn, spans, new_span_ids)
                conn.commit()
            except Exception:
                conn.rollback()
                raise

            if not attributed_ids:
                return []
            # `placeholders` is a fixed run of `?` marks (one per id), the
            # values themselves stay bound as query parameters below.
            placeholders = ",".join("?" for _ in attributed_ids)
            select_sql = (
                f"SELECT {_COLUMNS} FROM spans "  # noqa: S608
                f"WHERE span_id IN ({placeholders}) ORDER BY start_ns"
            )
            rows = conn.execute(select_sql, tuple(attributed_ids)).fetchall()
            return [_row_to_record(row) for row in rows]

    @staticmethod
    def _insert_spans(conn: sqlite3.Connection, spans: list[SpanRecord]) -> set[str]:
        """Insert every span, `INSERT OR IGNORE` on `span_id`; return the new ids."""
        new_span_ids: set[str] = set()
        received_ns = time.time_ns()
        for span in spans:
            cursor = conn.execute(
                _INSERT_SQL,
                (
                    span.span_id,
                    span.trace_id,
                    span.parent_span_id,
                    span.name,
                    span.kind,
                    span.status_code,
                    span.status_message,
                    span.start_ns,
                    span.end_ns,
                    json.dumps(span.attributes),
                    json.dumps(span.resource),
                    span.scope,
                    received_ns,
                ),
            )
            if cursor.rowcount:
                new_span_ids.add(span.span_id)
        return new_span_ids

    @staticmethod
    def _attribute_turns(
        conn: sqlite3.Connection, spans: list[SpanRecord], new_span_ids: set[str]
    ) -> set[str]:
        """For each newly inserted `turn` row, backfill its whole trace."""
        attributed: set[str] = set()
        for span in spans:
            if span.span_id not in new_span_ids or span.name != TURN_SPAN_NAME:
                continue
            session_id = span.attributes.get(ATTR_SESSION_ID)
            message_id = span.attributes.get(ATTR_MESSAGE_ID)
            if session_id is None or message_id is None:
                continue
            rows = conn.execute(
                "UPDATE spans SET session_id = ?, message_id = ? "
                "WHERE trace_id = ? AND session_id IS NULL RETURNING span_id",
                (session_id, message_id, span.trace_id),
            ).fetchall()
            attributed.update(row["span_id"] for row in rows)
        return attributed

    @staticmethod
    def _attribute_children(
        conn: sqlite3.Connection, spans: list[SpanRecord], new_span_ids: set[str]
    ) -> set[str]:
        """For each other newly inserted row, copy ids from its trace's `turn` row."""
        attributed: set[str] = set()
        for span in spans:
            if span.span_id not in new_span_ids or span.name == TURN_SPAN_NAME:
                continue
            turn_row = conn.execute(
                "SELECT session_id, message_id FROM spans "
                "WHERE trace_id = ? AND name = ? AND session_id IS NOT NULL",
                (span.trace_id, TURN_SPAN_NAME),
            ).fetchone()
            if turn_row is None:
                continue
            rows = conn.execute(
                "UPDATE spans SET session_id = ?, message_id = ? "
                "WHERE span_id = ? AND session_id IS NULL RETURNING span_id",
                (turn_row["session_id"], turn_row["message_id"], span.span_id),
            ).fetchall()
            attributed.update(row["span_id"] for row in rows)
        return attributed

    def spans_for_trace(self, trace_id: str) -> list[SpanRecord]:
        with self._lock:
            rows = self._conn.execute(_SELECT_BY_TRACE_SQL, (trace_id,)).fetchall()
        return [_row_to_record(row) for row in rows]

    def spans_for_message(self, session_id: str, message_id: str) -> list[SpanRecord]:
        with self._lock:
            rows = self._conn.execute(
                _SELECT_BY_MESSAGE_SQL, (session_id, message_id)
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    def span(self, span_id: str) -> SpanRecord | None:
        with self._lock:
            row = self._conn.execute(_SELECT_BY_SPAN_SQL, (span_id,)).fetchone()
        return None if row is None else _row_to_record(row)

    def turn_spans(self, session_id: str | None = None) -> list[SpanRecord]:
        """Every `turn` row, ordered by start time, optionally scoped to one session."""
        with self._lock:
            if session_id is None:
                rows = self._conn.execute(
                    _SELECT_TURNS_SQL, (TURN_SPAN_NAME,)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    _SELECT_TURNS_FOR_SESSION_SQL, (TURN_SPAN_NAME, session_id)
                ).fetchall()
        return [_row_to_record(row) for row in rows]

    def session_ids(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT session_id FROM spans WHERE session_id IS NOT NULL"
            ).fetchall()
        return [row["session_id"] for row in rows]

    def last_received_ns(self) -> int | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(received_ns) AS latest FROM spans"
            ).fetchone()
        latest: int | None = row["latest"]
        return latest

    def session_ids_for_service(self, service_name: str) -> list[str]:
        """Sessions with a span whose resource `service.name` is `service_name`."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT session_id FROM spans WHERE session_id IS NOT NULL "
                "AND json_extract(resource, '$.\"service.name\"') = ?",
                (service_name,),
            ).fetchall()
        return [row["session_id"] for row in rows]

    def delete_older_than(self, cutoff_ns: int) -> list[str]:
        """Delete spans with `end_ns < cutoff_ns`; return the sessions they were in."""
        with self._lock:
            rows = self._conn.execute(
                "DELETE FROM spans WHERE end_ns < ? RETURNING session_id", (cutoff_ns,)
            ).fetchall()
            self._conn.commit()
        return sorted({row["session_id"] for row in rows if row["session_id"]})

    def delete_sessions(self, session_ids: list[str]) -> None:
        """Delete every span of `session_ids`, unattributed children included."""
        with self._lock:
            try:
                for start in range(0, len(session_ids), _DELETE_BATCH):
                    batch = session_ids[start : start + _DELETE_BATCH]
                    # One `?` per id; the ids stay bound as parameters.
                    marks = ",".join("?" for _ in batch)
                    self._conn.execute(
                        "DELETE FROM spans WHERE session_id IN "  # noqa: S608
                        f"({marks}) OR trace_id IN (SELECT trace_id FROM spans "
                        f"WHERE session_id IN ({marks}))",
                        (*batch, *batch),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
