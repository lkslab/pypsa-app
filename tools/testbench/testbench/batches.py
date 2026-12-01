"""Batch store: which batch, trial and interview owns a session, and how it went.

Four tables in the console's SQLite file (`config.db_path`), beside the span
store's `spans` table. The driver writes them directly at the end of each
interview; the console reads membership from them. The results directory keeps
the evidence files only.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from testbench.client import TokenTotals
from testbench.evals.outcome import ExpectationResult
from testbench.evals.pricing import CostParts
from testbench.evals.report import BatchManifest
from testbench.evals.retrieval.score import RetrievalScore

if TYPE_CHECKING:
    from pathlib import Path

    from testbench.evals.outcome import Outcome

_MEMORY_PATH = ":memory:"
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
  batch TEXT PRIMARY KEY, manifest TEXT NOT NULL,
  started_at TEXT NOT NULL, finished_at TEXT);
CREATE TABLE IF NOT EXISTS trials (
  trial_id TEXT PRIMARY KEY, trial_key TEXT, case_name TEXT NOT NULL,
  kind TEXT NOT NULL, tier TEXT NOT NULL, trial_index INTEGER NOT NULL,
  origin_batch TEXT NOT NULL, recorded_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS trials_key ON trials(trial_key);
CREATE TABLE IF NOT EXISTS interviews (
  batch TEXT NOT NULL, name TEXT NOT NULL, session_id TEXT, project_id TEXT,
  trial_id TEXT NOT NULL, reused INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (batch, name));
CREATE INDEX IF NOT EXISTS interviews_session ON interviews(session_id);
CREATE TABLE IF NOT EXISTS outcomes (
  trial_id TEXT PRIMARY KEY, status TEXT NOT NULL, passed INTEGER,
  expectations TEXT NOT NULL, metrics TEXT, judges TEXT NOT NULL,
  tokens TEXT NOT NULL, sim_tokens TEXT NOT NULL, cost_eur REAL);
"""

_NEW_COLUMNS = {
    "batches": {
        "state": "TEXT NOT NULL DEFAULT 'running'",
        "trigger_id": "INTEGER",
        "reason": "TEXT",
        "exit_code": "INTEGER",
        "stderr_tail": "TEXT",
        "aa": "INTEGER NOT NULL DEFAULT 0",
        "queued_at": "TEXT",
        "pr_number": "INTEGER",
        "pr_sha": "TEXT",
    },
    "outcomes": {"judge_tokens": "TEXT", "cost_parts": "TEXT"},
    "interviews": {"deleted_at": "TEXT"},
}

BatchState = Literal["queued", "running", "finished", "failed", "cancelled", "skipped"]


def _migrate(conn: sqlite3.Connection) -> None:
    """Add the columns an older store lacks, keeping its rows."""
    for table, columns in _NEW_COLUMNS.items():
        have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in columns.items():
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                if (table, name) == ("batches", "state"):
                    conn.execute(
                        "UPDATE batches SET state = 'finished' "
                        "WHERE finished_at IS NOT NULL"
                    )
    conn.commit()


_ROW_SQL = """
SELECT i.batch, i.name, i.session_id, i.project_id, i.reused, t.trial_id,
  t.trial_key, t.case_name, t.kind, t.tier, t.trial_index, t.origin_batch,
  t.recorded_at, o.status, o.passed, o.expectations, o.metrics, o.judges, o.tokens,
  o.sim_tokens, o.cost_eur, o.judge_tokens, o.cost_parts
FROM interviews i
JOIN trials t ON t.trial_id = i.trial_id
JOIN outcomes o ON o.trial_id = i.trial_id
"""


class BatchRow(BaseModel):
    """One batch with the console's state columns and its manifest."""

    batch: str
    trigger_id: int | None
    state: BatchState
    reason: str | None
    exit_code: int | None
    stderr_tail: str | None
    aa: bool
    queued_at: datetime | None
    pr_number: int | None = None
    pr_sha: str | None = None
    started_at: datetime
    finished_at: datetime | None
    manifest: BatchManifest | None


class Recovery(BaseModel):
    """What a console restart found: batches it failed and batches to requeue."""

    failed: list[tuple[str, int | None]] = Field(default_factory=list)
    queued: list[str] = Field(default_factory=list)


def _metrics_json(outcome: Outcome) -> str | None:
    """The metrics column: the interview's metrics, or a retrieval score."""
    held = outcome.retrieval or outcome.metrics
    return held.model_dump_json() if held else None


class Membership(BaseModel):
    """One session's eval batch membership: which batch, interview, outcome."""

    batch: str
    interview: str
    status: str


class TrialRow(BaseModel):
    """One interview of a batch with the trial and outcome it points at.

    A reused interview carries the original trial's results and `reused=True`;
    its `interview` is its own name in this batch and `origin_batch` the batch
    the trial was run in.
    """

    batch: str
    interview: str
    case_name: str
    kind: str
    tier: str
    trial_index: int
    trial_id: str
    trial_key: str | None
    origin_batch: str
    recorded_at: datetime
    status: str
    passed: bool | None
    expectations: list[ExpectationResult] = Field(default_factory=list)
    reused: bool = False
    cost_eur: float | None = None
    tokens: TokenTotals = Field(default_factory=TokenTotals)
    sim_tokens: TokenTotals = Field(default_factory=TokenTotals)
    judge_tokens: TokenTotals = Field(default_factory=TokenTotals)
    cost_parts: CostParts | None = None
    judges: dict[str, Any] = Field(default_factory=dict)
    retrieval: RetrievalScore | None = None
    session_id: str | None = None
    project_id: str | None = None


def _stamp(moment: datetime) -> str:
    """A fixed-width UTC string, so text comparison orders like time."""
    return moment.astimezone(UTC).strftime(_TIME_FORMAT)


def _parse(text: str) -> datetime:
    return datetime.strptime(text, _TIME_FORMAT).replace(tzinfo=UTC)


def _opt(text: str | None) -> datetime | None:
    return None if text is None else _parse(text)


def _to_batch_row(raw: sqlite3.Row) -> BatchRow:
    manifest = BatchManifest.model_validate_json(raw["manifest"])
    return BatchRow(
        batch=raw["batch"],
        trigger_id=raw["trigger_id"],
        state=raw["state"],
        reason=raw["reason"],
        exit_code=raw["exit_code"],
        stderr_tail=raw["stderr_tail"],
        aa=bool(raw["aa"]),
        queued_at=_opt(raw["queued_at"]),
        pr_number=raw["pr_number"],
        pr_sha=raw["pr_sha"],
        started_at=_parse(raw["started_at"]),
        finished_at=_opt(raw["finished_at"]),
        manifest=manifest,
    )


def _to_row(raw: sqlite3.Row) -> TrialRow:
    retrieval = (
        RetrievalScore.model_validate_json(raw["metrics"])
        if raw["kind"] == "retrieval" and raw["metrics"]
        else None
    )
    return TrialRow(
        batch=raw["batch"],
        interview=raw["name"],
        case_name=raw["case_name"],
        kind=raw["kind"],
        tier=raw["tier"],
        trial_index=raw["trial_index"],
        trial_id=raw["trial_id"],
        trial_key=raw["trial_key"],
        origin_batch=raw["origin_batch"],
        recorded_at=_parse(raw["recorded_at"]),
        status=raw["status"],
        passed=None if raw["passed"] is None else bool(raw["passed"]),
        expectations=[
            ExpectationResult.model_validate(item)
            for item in json.loads(raw["expectations"])
        ],
        reused=bool(raw["reused"]),
        cost_eur=raw["cost_eur"],
        tokens=TokenTotals.model_validate_json(raw["tokens"]),
        sim_tokens=TokenTotals.model_validate_json(raw["sim_tokens"]),
        judge_tokens=(
            TokenTotals.model_validate_json(raw["judge_tokens"])
            if raw["judge_tokens"]
            else TokenTotals()
        ),
        cost_parts=(
            CostParts.model_validate_json(raw["cost_parts"])
            if raw["cost_parts"]
            else None
        ),
        judges=json.loads(raw["judges"]),
        retrieval=retrieval,
        session_id=raw["session_id"],
        project_id=raw["project_id"],
    )


class BatchStore:
    """Batches, trials, interviews and outcomes in one SQLite file, WAL.

    Opens its own connection, like `SpanStore`, so the driver and the console
    can hold the same file; every method holds one lock so threads share the
    connection.
    """

    def __init__(self, path: Path) -> None:
        if str(path) != _MEMORY_PATH:
            path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        _migrate(self._conn)
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def start_batch(self, manifest: BatchManifest) -> None:
        """Record the batch with its manifest (replacing an earlier start)."""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO batches (batch, manifest, started_at, aa) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(batch) DO UPDATE SET manifest = excluded.manifest, "
                "started_at = excluded.started_at, finished_at = NULL, "
                "aa = excluded.aa",
                (
                    manifest.batch,
                    manifest.model_dump_json(),
                    _stamp(manifest.started_at),
                    int(manifest.aa),
                ),
            )

    def manifest(self, batch: str) -> BatchManifest | None:
        """The manifest `batch` was started with, or None when it is unknown."""
        from testbench.evals.report import BatchManifest  # noqa: PLC0415 - import cycle

        with self._lock:
            raw = self._conn.execute(
                "SELECT manifest FROM batches WHERE batch = ?", (batch,)
            ).fetchone()
        return None if raw is None else BatchManifest.model_validate_json(raw[0])

    def finish_batch(self, batch: str, at: datetime) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE batches SET finished_at = ?, "
                "state = CASE WHEN state = 'running' THEN 'finished' ELSE state END "
                "WHERE batch = ?",
                (_stamp(at), batch),
            )

    def record(  # noqa: PLR0913
        self,
        batch: str,
        outcome: Outcome,
        trial_key: str | None,
        trial_index: int,
        *,
        judges: dict[str, Any] | None = None,
        cost_eur: float | None = None,
        judge_tokens: TokenTotals | None = None,
        cost_parts: CostParts | None = None,
        at: datetime | None = None,
    ) -> str:
        """Write the trial, its interview row and its outcome; return the trial id.

        Recording an interview again replaces what it recorded before.
        """
        trial_id = uuid4().hex
        recorded = _stamp(at or datetime.now(UTC))
        with self._lock, self._conn:
            self._drop_interview(batch, outcome.name)
            self._conn.execute(
                "INSERT INTO trials VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    trial_id,
                    trial_key,
                    outcome.key,
                    outcome.kind,
                    outcome.tier,
                    trial_index,
                    batch,
                    recorded,
                ),
            )
            self._conn.execute(
                "INSERT INTO interviews (batch, name, session_id, project_id, "
                "trial_id, reused) VALUES (?, ?, ?, ?, ?, 0)",
                (
                    batch,
                    outcome.name,
                    str(outcome.session_id) if outcome.session_id else None,
                    str(outcome.project_id) if outcome.project_id else None,
                    trial_id,
                ),
            )
            self._conn.execute(
                "INSERT INTO outcomes (trial_id, status, passed, expectations, "
                "metrics, judges, tokens, sim_tokens, cost_eur, judge_tokens, "
                "cost_parts) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    trial_id,
                    outcome.status,
                    None if outcome.passed is None else int(outcome.passed),
                    json.dumps([e.model_dump() for e in outcome.expectations]),
                    _metrics_json(outcome),
                    json.dumps(judges or {}),
                    outcome.tokens.model_dump_json(),
                    outcome.sim_tokens.model_dump_json(),
                    cost_eur,
                    (judge_tokens or outcome.judge_tokens).model_dump_json(),
                    cost_parts.model_dump_json() if cost_parts else None,
                ),
            )
        return trial_id

    def record_reused(self, batch: str, interview: str, trial: TrialRow) -> None:
        """An interview of `batch` that ran nothing and points at `trial`."""
        with self._lock, self._conn:
            own = self._conn.execute(
                "SELECT 1 FROM interviews "
                "WHERE batch = ? AND name = ? AND trial_id = ?",
                (batch, interview, trial.trial_id),
            ).fetchone()
            if own is not None:
                return
            self._drop_interview(batch, interview)
            self._conn.execute(
                "INSERT INTO interviews (batch, name, session_id, project_id, "
                "trial_id, reused) VALUES (?, ?, NULL, ?, ?, 1)",
                (batch, interview, trial.project_id, trial.trial_id),
            )

    def _drop_interview(self, batch: str, interview: str) -> None:
        """Forget an interview's earlier record. The caller holds the lock.

        Its trial goes with it unless another interview still points at it.
        """
        previous = self._conn.execute(
            "SELECT trial_id, reused FROM interviews WHERE batch = ? AND name = ?",
            (batch, interview),
        ).fetchone()
        if previous is None:
            return
        self._conn.execute(
            "DELETE FROM interviews WHERE batch = ? AND name = ?", (batch, interview)
        )
        trial_id = previous["trial_id"]
        if previous["reused"]:
            return
        still_used = self._conn.execute(
            "SELECT 1 FROM interviews WHERE trial_id = ? LIMIT 1", (trial_id,)
        ).fetchone()
        if still_used is None:
            self._conn.execute("DELETE FROM outcomes WHERE trial_id = ?", (trial_id,))
            self._conn.execute("DELETE FROM trials WHERE trial_id = ?", (trial_id,))

    def find_trial(self, trial_key: str, since: datetime) -> TrialRow | None:
        """The newest `trial_key` trial at or after `since` that actually ran.

        `infra` and cap-skipped `budget` trials are not reusable.

        Returned as the row of the interview that ran it, not a reuse of it.
        """
        with self._lock:
            raw = self._conn.execute(
                f"{_ROW_SQL} WHERE t.trial_key = ? AND t.recorded_at >= ? "
                "AND o.status NOT IN ('infra', 'budget') AND i.reused = 0 "
                "ORDER BY t.recorded_at DESC LIMIT 1",
                (trial_key, _stamp(since)),
            ).fetchone()
        return None if raw is None else _to_row(raw)

    def membership(self) -> dict[str, Membership]:
        """Each recorded session's batch, interview and status."""
        with self._lock:
            raws = self._conn.execute(
                "SELECT i.batch, i.name, i.session_id, o.status FROM interviews i "
                "JOIN outcomes o ON o.trial_id = i.trial_id "
                "WHERE i.session_id IS NOT NULL"
            ).fetchall()
        return {
            raw["session_id"]: Membership(
                batch=raw["batch"], interview=raw["name"], status=raw["status"]
            )
            for raw in raws
        }

    def rows(self, batch: str) -> list[TrialRow]:
        """Every interview of `batch`, by case then trial index."""
        with self._lock:
            raws = self._conn.execute(
                f"{_ROW_SQL} WHERE i.batch = ? "
                "ORDER BY t.case_name, t.trial_index, i.name",
                (batch,),
            ).fetchall()
        return [_to_row(raw) for raw in raws]

    def enqueue(
        self,
        batch: str,
        trigger_id: int | None,
        aa: bool,  # noqa: FBT001
        at: datetime,
        pr_number: int | None = None,
        pr_sha: str | None = None,
    ) -> None:
        """A `queued` row with a placeholder manifest the driver later replaces."""
        placeholder = BatchManifest(batch=batch, started_at=at, aa=aa)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO batches (batch, manifest, started_at, state, "
                "trigger_id, aa, queued_at, pr_number, pr_sha) "
                "VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?)",
                (
                    batch,
                    placeholder.model_dump_json(),
                    _stamp(at),
                    trigger_id,
                    int(aa),
                    _stamp(at),
                    pr_number,
                    pr_sha,
                ),
            )

    def record_skipped(
        self, batch: str, trigger_id: int | None, reason: str, at: datetime
    ) -> None:
        placeholder = BatchManifest(batch=batch, started_at=at)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO batches (batch, manifest, started_at, finished_at, "
                "state, trigger_id, reason, queued_at) "
                "VALUES (?, ?, ?, ?, 'skipped', ?, ?, ?)",
                (
                    batch,
                    placeholder.model_dump_json(),
                    _stamp(at),
                    _stamp(at),
                    trigger_id,
                    reason,
                    _stamp(at),
                ),
            )

    def set_state(
        self,
        batch: str,
        state: BatchState,
        *,
        reason: str | None = None,
        exit_code: int | None = None,
        stderr_tail: str | None = None,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE batches SET state = ?, reason = COALESCE(?, reason), "
                "exit_code = COALESCE(?, exit_code), "
                "stderr_tail = COALESCE(?, stderr_tail) WHERE batch = ?",
                (state, reason, exit_code, stderr_tail, batch),
            )

    def set_stderr_tail(self, batch: str, stderr_tail: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE batches SET stderr_tail = ? WHERE batch = ?",
                (stderr_tail, batch),
            )

    def batch_rows(
        self, trigger_id: int | None = None, limit: int = 100
    ) -> list[BatchRow]:
        """Batches newest first, optionally of one trigger."""
        where = "" if trigger_id is None else "WHERE trigger_id = ? "
        args: tuple[Any, ...] = (limit,) if trigger_id is None else (trigger_id, limit)
        with self._lock:
            raws = self._conn.execute(
                f"SELECT * FROM batches {where}"  # noqa: S608
                "ORDER BY COALESCE(queued_at, started_at) DESC, batch DESC LIMIT ?",
                args,
            ).fetchall()
        return [_to_batch_row(raw) for raw in raws]

    def batch_row(self, batch: str) -> BatchRow | None:
        with self._lock:
            raw = self._conn.execute(
                "SELECT * FROM batches WHERE batch = ?", (batch,)
            ).fetchone()
        return None if raw is None else _to_batch_row(raw)

    def last_finished_manifest(self, trigger_id: int) -> BatchManifest | None:
        with self._lock:
            raw = self._conn.execute(
                "SELECT manifest FROM batches WHERE trigger_id = ? "
                "AND state = 'finished' ORDER BY finished_at DESC LIMIT 1",
                (trigger_id,),
            ).fetchone()
        return None if raw is None else BatchManifest.model_validate_json(raw[0])

    def last_queued_at(self, trigger_id: int) -> datetime | None:
        """When the trigger last got a batch row, of any state."""
        with self._lock:
            raw = self._conn.execute(
                "SELECT MAX(COALESCE(queued_at, started_at)) FROM batches "
                "WHERE trigger_id = ?",
                (trigger_id,),
            ).fetchone()
        return _opt(raw[0])

    def recover(self) -> Recovery:
        """Fail the console's `running` batches and list the `queued` ids.

        CLI batches (no `queued_at`) are not the console's to fail.
        """
        with self._lock, self._conn:
            failed = self._conn.execute(
                "SELECT batch, trigger_id FROM batches "
                "WHERE state = 'running' AND queued_at IS NOT NULL"
            ).fetchall()
            self._conn.execute(
                "UPDATE batches SET state = 'failed', reason = 'console restarted' "
                "WHERE state = 'running' AND queued_at IS NOT NULL"
            )
            raws = self._conn.execute(
                "SELECT batch FROM batches WHERE state = 'queued' "
                "ORDER BY COALESCE(queued_at, started_at), batch"
            ).fetchall()
        return Recovery(
            failed=[(raw[0], raw[1]) for raw in failed],
            queued=[raw[0] for raw in raws],
        )

    def expired_interviews(self, cutoff: datetime) -> list[TrialRow]:
        """Run interviews with a project or session, older than `cutoff`."""
        with self._lock:
            raws = self._conn.execute(
                f"{_ROW_SQL} WHERE i.reused = 0 AND i.deleted_at IS NULL "
                "AND (i.project_id IS NOT NULL OR i.session_id IS NOT NULL) "
                "AND t.recorded_at < ? ORDER BY t.recorded_at, i.name",
                (_stamp(cutoff),),
            ).fetchall()
        return [_to_row(raw) for raw in raws]

    def mark_deleted(self, batch: str, interview: str, at: datetime) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE interviews SET deleted_at = ? WHERE batch = ? AND name = ?",
                (_stamp(at), batch, interview),
            )
