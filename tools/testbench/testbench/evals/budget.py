"""The batch's run-cost ledger: what its runs have cost so far, and the cap.

The app's ledger prices each run's compute and reports it on the run status.
One ledger per batch, shared by its interviews: each tracks the runs it
dispatched, refreshes the ledger while it waits on them, and stops once the
cap is reached. Nothing here estimates ahead; the cap is read off what the
app has already charged, so the spend can overshoot by at most the jobs in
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

    from testbench.client import AppClient, AppCost


class BudgetExhausted(Exception):  # noqa: N818, the harness's exception names carry no suffix
    """The batch has spent its cap; the in-flight run was cancelled."""


class RunSpend(BaseModel):
    """One run's cost so far."""

    run_id: UUID
    eur: float = 0.0


class Spend(BaseModel):
    """The ledger's state, what `budget.json` holds."""

    cap_eur: float | None
    eur: float = 0.0
    runs: list[RunSpend] = Field(default_factory=list)
    exhausted_at: str | None = None
    refreshed_at: str | None = None


class Budget:
    """The batch's ledger over the runs its interviews dispatched."""

    def __init__(self, client: AppClient, *, cap_eur: float | None) -> None:
        self._client = client
        self._cap = cap_eur
        self._runs: dict[UUID, RunSpend] = {}
        self._exhausted_at: str | None = None
        self._refreshed_at: str | None = None

    @property
    def cap_eur(self) -> float | None:
        return self._cap

    def track(self, run_id: UUID) -> None:
        """Remember a run so its cost counts from the next refresh on."""
        self._runs.setdefault(run_id, RunSpend(run_id=run_id))

    @property
    def tracked(self) -> list[UUID]:
        return list(self._runs)

    async def refresh(self) -> Spend:
        """Re-read every tracked run's cost and recompute the totals."""
        for run_id, spend in self._runs.items():
            cost = await self._client.run_cost(run_id)
            spend.eur = cost.eur if cost is not None else 0.0
        return self._settle()

    def record(self, run_id: UUID, cost: AppCost | None) -> Spend:
        """Take a run's already-read cost and recompute the totals."""
        self.track(run_id)
        self._runs[run_id].eur = cost.eur if cost is not None else 0.0
        return self._settle()

    def _settle(self) -> Spend:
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
        # -inf, not 0, so the first poll refreshes on a freshly booted host too.
        self._last = float("-inf")

    async def __call__(self) -> None:
        now = time.monotonic()
        if now - self._last < self._interval:
            return
        self._last = now
        try:
            await self._budget.refresh()
        except AppError:
            # A failed status read costs only this poll, the next one reads again.
            return
        if not self._budget.exhausted():
            return
        for run_id in self._run_ids:
            await self._budget._client.cancel_run(run_id)  # noqa: SLF001 - the ledger owns the client
        spend = self._budget.spend()
        msg = f"run cost cap reached: {spend.eur:.2f} EUR of {spend.cap_eur} EUR"
        raise BudgetExhausted(msg)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def read_budget(dir: Path) -> Spend | None:  # noqa: A002 - interface-fixed name
    path = dir / "budget.json"
    if not path.is_file():
        return None
    return Spend.model_validate(json.loads(path.read_text()))
