"""The batch's core-hour ledger: what its runs have cost so far, and the cap.

A metered backend (z3) bills per core-hour; the app records every job's
`wall_seconds` and `threads`, so a run's cost is their product summed over
the jobs it executed (a cached job ran nothing and costs nothing). One
ledger per batch, shared by its interviews: each tracks the runs it
dispatched, refreshes the ledger while it waits on them, and stops once the
cap is reached. Nothing here estimates ahead; the cap is read off what the
app has already recorded, so the spend can overshoot by at most the jobs in
flight at the moment the ledger notices.
"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING
from uuid import UUID  # noqa: TC003 - pydantic needs it for the fields below

from pydantic import BaseModel, Field

from testbench.client import AppError

if TYPE_CHECKING:
    from pathlib import Path

    from testbench.client import AppClient

SECONDS_PER_HOUR = 3600.0


class BudgetExhausted(Exception):  # noqa: N818, the harness's exception names carry no suffix
    """The batch has spent its cap; the in-flight run was cancelled."""


class RunSpend(BaseModel):
    """One run's cost so far."""

    run_id: UUID
    core_hours: float = 0.0
    eur: float = 0.0
    jobs: int = 0


class Spend(BaseModel):
    """The ledger's state, what `budget.json` holds."""

    cap_eur: float | None
    core_hour_eur: float
    core_hours: float = 0.0
    eur: float = 0.0
    runs: list[RunSpend] = Field(default_factory=list)
    exhausted_at: str | None = None
    refreshed_at: str | None = None


def core_hours_of(jobs: list[dict[str, object]]) -> tuple[float, int]:
    """The core-hours a run's job rows add up to, and how many jobs ran.

    A job counts when it has a wall time and was not a cache hit; `threads`
    missing means one core.
    """
    total = 0.0
    counted = 0
    for job in jobs:
        wall = job.get("wall_seconds")
        if not isinstance(wall, (int, float)) or wall <= 0:
            continue
        if str(job.get("cache") or "").lower() == "hit":
            continue
        threads = job.get("threads")
        cores = threads if isinstance(threads, int) and threads > 0 else 1
        total += float(wall) * cores / SECONDS_PER_HOUR
        counted += 1
    return total, counted


class Budget:
    """The batch's ledger over the runs its interviews dispatched."""

    def __init__(
        self, client: AppClient, *, cap_eur: float | None, core_hour_eur: float
    ) -> None:
        self._client = client
        self._cap = cap_eur
        self._rate = core_hour_eur
        self._runs: dict[UUID, RunSpend] = {}
        self._exhausted_at: str | None = None
        self._refreshed_at: str | None = None

    @property
    def cap_eur(self) -> float | None:
        return self._cap

    def track(self, run_id: UUID) -> None:
        """Remember a run so its jobs count from the next refresh on."""
        self._runs.setdefault(run_id, RunSpend(run_id=run_id))

    @property
    def tracked(self) -> list[UUID]:
        return list(self._runs)

    async def refresh(self) -> Spend:
        """Re-read every tracked run's jobs and recompute the totals."""
        for run_id, spend in self._runs.items():
            jobs = await self._client.run_jobs(run_id)
            hours, counted = core_hours_of(jobs)
            spend.core_hours = hours
            spend.eur = hours * self._rate
            spend.jobs = counted
        self._refreshed_at = _now()
        state = self.spend()
        if self._cap is not None and state.eur >= self._cap and not self._exhausted_at:
            self._exhausted_at = self._refreshed_at
            state.exhausted_at = self._exhausted_at
        return state

    def spend(self) -> Spend:
        """The totals as last refreshed; no request."""
        runs = list(self._runs.values())
        return Spend(
            cap_eur=self._cap,
            core_hour_eur=self._rate,
            core_hours=sum(r.core_hours for r in runs),
            eur=sum(r.eur for r in runs),
            runs=runs,
            exhausted_at=self._exhausted_at,
            refreshed_at=self._refreshed_at,
        )

    def exhausted(self) -> bool:
        """Whether a refresh has found the cap reached. Without a cap, never."""
        return self._exhausted_at is not None

    def run_spend(self, run_id: UUID) -> RunSpend | None:
        return self._runs.get(run_id)

    def write(self, dir: Path) -> None:  # noqa: A002 - interface-fixed name
        (dir / "budget.json").write_text(self.spend().model_dump_json(indent=2) + "\n")


class BudgetWatch:
    """What an interview passes as `wait_for_resume`'s `on_poll`: refreshes
    the ledger every `interval` seconds and, once the cap is reached, cancels
    the runs it is waiting on and raises `BudgetExhausted`."""

    def __init__(
        self, budget: Budget, run_ids: list[UUID], *, interval: float = 60.0
    ) -> None:
        self._budget = budget
        self._run_ids = run_ids
        self._interval = interval
        self._last = 0.0

    async def __call__(self) -> None:
        now = time.monotonic()
        if now - self._last < self._interval:
            return
        self._last = now
        try:
            await self._budget.refresh()
        except AppError:
            # A failed read of the job rows is this poll's loss, not the
            # interview's: the next poll reads again.
            return
        if not self._budget.exhausted():
            return
        for run_id in self._run_ids:
            await self._budget._client.cancel_run(run_id)  # noqa: SLF001 - the ledger owns the client
        spend = self._budget.spend()
        msg = f"core-hour cap reached: {spend.eur:.2f} EUR of {spend.cap_eur} EUR"
        raise BudgetExhausted(msg)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def read_budget(dir: Path) -> Spend | None:  # noqa: A002 - interface-fixed name
    path = dir / "budget.json"
    if not path.is_file():
        return None
    return Spend.model_validate(json.loads(path.read_text()))
