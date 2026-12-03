"""The console's triggers and settings: when a batch runs and with which limits.

Two tables in the console's SQLite file, beside the batch store's. A trigger is
one row; `settings` holds the pass^k `k`, the pass threshold and the price
table as JSON values.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal, Self

from pydantic import BaseModel, Field, TypeAdapter, model_validator

from testbench.evals.pricing import ModelPrice

if TYPE_CHECKING:
    from pathlib import Path

    from testbench.config import BenchConfig

_MEMORY_PATH = ":memory:"
_SEEDED = "triggers_seeded"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS triggers (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL CHECK(kind IN ('schedule','pr')),
  schedule TEXT, pr_number INTEGER, kinds TEXT, tier TEXT, only_names TEXT,
  trials INTEGER,
  until TEXT NOT NULL DEFAULT 'bundle', reuse INTEGER NOT NULL DEFAULT 1,
  aa INTEGER NOT NULL DEFAULT 0, token_cap INTEGER, eur_cap REAL,
  enabled INTEGER NOT NULL DEFAULT 0, last_batch TEXT, last_state TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

_NEW_COLUMNS = {"pr_number": "INTEGER"}

_PRICES: TypeAdapter[dict[str, ModelPrice | None]] = TypeAdapter(
    dict[str, ModelPrice | None]
)
_FIELDS = [
    "name",
    "kind",
    "schedule",
    "pr_number",
    "kinds",
    "tier",
    "only_names",
    "trials",
    "until",
    "reuse",
    "aa",
    "token_cap",
    "eur_cap",
    "enabled",
]
_BOOLS = {"reuse", "aa", "enabled"}


class TriggerIn(BaseModel):
    """The editable fields of a trigger.

    `kinds` and `only_names` are comma-separated. A null `trials` means "k from
    settings at start, else 1".
    """

    name: str = Field(min_length=1)
    kind: Literal["schedule", "pr"] = "schedule"
    schedule: str | None = None
    pr_number: int | None = Field(default=None, ge=1)
    kinds: str | None = None
    tier: str | None = None
    only_names: str | None = None
    trials: int | None = Field(default=None, ge=1)
    until: Literal["bundle", "results"] = "bundle"
    reuse: bool = True
    aa: bool = False
    token_cap: int | None = Field(default=None, ge=1)
    eur_cap: float | None = Field(default=None, ge=0)
    enabled: bool = False

    @model_validator(mode="after")
    def _kind_needs_its_target(self) -> Self:
        if self.kind == "pr":
            if self.pr_number is None:
                msg = "a pr trigger needs a pr_number"
                raise ValueError(msg)
            self.schedule = None
        elif not (self.schedule and self.schedule.strip()):
            msg = "a schedule trigger needs a cron expression"
            raise ValueError(msg)
        return self


class Trigger(TriggerIn):
    id: int
    last_batch: str | None = None
    last_state: str | None = None
    created_at: str
    updated_at: str


class Settings(BaseModel):
    k: int | None = Field(default=None, ge=1)
    threshold: float | None = Field(default=None, ge=0, le=1)
    prices: dict[str, ModelPrice | None] = Field(default_factory=dict)


class SettingsOut(Settings):
    """`Settings` as the console reads it, with the roles each priced model plays."""

    price_roles: dict[str, list[str]] = Field(default_factory=dict)


def price_roles(config: BenchConfig) -> dict[str, list[str]]:
    """Each priced model with the roles (sim, judge) it fills."""
    roles: dict[str, list[str]] = {}
    for role, model in (
        ("sim", config.sim_model),
        ("judge", config.judge_model or config.sim_model),
    ):
        roles.setdefault(model, []).append(role)
    return roles


_SEEDS = (
    TriggerIn(
        name="regression nightly",
        schedule="0 2 * * *",
        tier="regression",
        trials=None,
    ),
    TriggerIn(
        name="capability weekly",
        schedule="0 3 * * 0",
        tier="capability",
        trials=1,
    ),
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _to_trigger(raw: sqlite3.Row) -> Trigger:
    data = dict(raw)
    for name in _BOOLS:
        data[name] = bool(data[name])
    return Trigger.model_validate(data)


class TriggerStore:
    """Triggers and settings in the console's SQLite file; one lock, one connection."""

    def __init__(self, path: Path) -> None:
        if str(path) != _MEMORY_PATH:
            path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        """Add the columns an older triggers table lacks, keeping its rows."""
        have = {row[1] for row in self._conn.execute("PRAGMA table_info(triggers)")}
        for name, decl in _NEW_COLUMNS.items():
            if name not in have:
                self._conn.execute(f"ALTER TABLE triggers ADD COLUMN {name} {decl}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _values(self, data: TriggerIn) -> list[object]:
        dumped = data.model_dump()
        return [int(dumped[f]) if f in _BOOLS else dumped[f] for f in _FIELDS]

    def list(self) -> list[Trigger]:
        with self._lock:
            raws = self._conn.execute("SELECT * FROM triggers ORDER BY id").fetchall()
        return [_to_trigger(raw) for raw in raws]

    def get(self, trigger_id: int) -> Trigger | None:
        with self._lock:
            raw = self._conn.execute(
                "SELECT * FROM triggers WHERE id = ?", (trigger_id,)
            ).fetchone()
        return None if raw is None else _to_trigger(raw)

    def _insert(self, data: TriggerIn) -> int:
        now = _now()
        marks = ", ".join("?" * (len(_FIELDS) + 2))
        cur = self._conn.execute(
            f"INSERT INTO triggers ({', '.join(_FIELDS)}, created_at, updated_at) "  # noqa: S608
            f"VALUES ({marks})",
            [*self._values(data), now, now],
        )
        if cur.lastrowid is None:
            msg = "insert returned no row id"
            raise RuntimeError(msg)
        return cur.lastrowid

    def create(self, data: TriggerIn) -> Trigger:
        with self._lock, self._conn:
            trigger_id = self._insert(data)
        created = self.get(trigger_id)
        if created is None:
            msg = "created trigger vanished"
            raise RuntimeError(msg)
        return created

    def update(self, trigger_id: int, data: TriggerIn) -> Trigger | None:
        sets = ", ".join(f"{f} = ?" for f in _FIELDS)
        with self._lock, self._conn:
            cur = self._conn.execute(
                f"UPDATE triggers SET {sets}, updated_at = ? WHERE id = ?",  # noqa: S608
                [*self._values(data), _now(), trigger_id],
            )
        return self.get(trigger_id) if cur.rowcount else None

    def delete(self, trigger_id: int) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM triggers WHERE id = ?", (trigger_id,))
        return cur.rowcount > 0

    def set_last(self, trigger_id: int, batch: str, state: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE triggers SET last_batch = ?, last_state = ? WHERE id = ?",
                (batch, state, trigger_id),
            )

    def seed_defaults(self) -> bool:
        """Insert the two disabled seeds once: an empty table, never seeded."""
        with self._lock, self._conn:
            empty = self._conn.execute("SELECT 1 FROM triggers LIMIT 1").fetchone()
            seeded = self._conn.execute(
                "SELECT 1 FROM settings WHERE key = ?", (_SEEDED,)
            ).fetchone()
            if empty is not None or seeded is not None:
                return False
            for seed in _SEEDS:
                self._insert(seed)
            self._conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, 'true')", (_SEEDED,)
            )
        return True

    def settings(self, models: tuple[str, ...]) -> Settings:
        """The settings with `prices` holding exactly `models`, None when unset."""
        with self._lock:
            raws = self._conn.execute("SELECT key, value FROM settings").fetchall()
        stored = {raw["key"]: raw["value"] for raw in raws}
        values = {
            key: json.loads(stored[key])
            for key in Settings.model_fields
            if key in stored and key != "prices"
        }
        held = _PRICES.validate_json(stored.get("prices", "{}"))
        values["prices"] = {model: held.get(model) for model in models}
        return Settings.model_validate(values)

    def put_settings(self, value: Settings, models: tuple[str, ...]) -> None:
        """Write `value`, keeping only the prices of `models`."""
        prices = {model: value.prices.get(model) for model in models}
        pairs = {
            "k": json.dumps(value.k),
            "threshold": json.dumps(value.threshold),
            "prices": _PRICES.dump_json(prices).decode(),
        }
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                list(pairs.items()),
            )
