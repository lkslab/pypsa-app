"""Token prices and the per-interview cost breakdown."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from testbench.evals.outcome import run_cost_eur

if TYPE_CHECKING:
    from testbench.client import TokenTotals
    from testbench.evals.outcome import Outcome
    from testbench.evals.pins import Pins

_PER = 1_000_000


class ModelPrice(BaseModel):
    """EUR per million tokens of each kind."""

    input: float
    output: float
    cache_read: float
    cache_write: float


# Keyed by model name as the app reports it.
PriceTable = dict[str, ModelPrice]


class CostParts(BaseModel):
    """An interview's cost by source; None where the source had no price."""

    assistant: float | None = None
    sim: float | None = None
    judge: float | None = None
    core_hours: float | None = None
    unpriced: list[str] = Field(default_factory=list)

    def total(self) -> float | None:
        """The sum of the priced parts, or None when none is priced."""
        parts = [
            p
            for p in (self.assistant, self.sim, self.judge, self.core_hours)
            if p is not None
        ]
        return sum(parts) if parts else None


def price_tokens(tokens: TokenTotals, model: str, prices: PriceTable) -> float | None:
    """EUR for the tokens at the model's price, or None when it has none.

    `tokens.input` already includes the cache_read and cache_write tokens (the
    pydantic-ai and app span convention), so only the remainder is charged at
    the plain input rate; the cache parts are charged at their own rates.
    """
    price = prices.get(model)
    if price is None:
        return None
    return (
        max(0, tokens.input - tokens.cache_read - tokens.cache_write) * price.input
        + tokens.output * price.output
        + tokens.cache_read * price.cache_read
        + tokens.cache_write * price.cache_write
    ) / _PER


def price_outcome(outcome: Outcome, pins: Pins, prices: PriceTable) -> CostParts:
    """An outcome's cost by source.

    Assistant and core-hours are the app's ledger amounts; sim and judge are
    priced here from the console rates at the pinned models. A session whose
    ledger read failed lists the assistant model as unpriced, so the total
    reads as incomplete rather than as the full spend.
    """
    unpriced: list[str] = []

    def note(names: list[str]) -> None:
        unpriced.extend(n for n in names if n not in unpriced)

    def local(tokens: TokenTotals, model: str) -> float | None:
        eur = price_tokens(tokens, model, prices)
        if eur is None:
            note([model])
        return eur

    cost = outcome.assistant_cost
    if cost is not None:
        note(cost.unpriced)
    elif outcome.session_id is not None:
        note([outcome.assistant_model or pins.assistant_model])
    for run in outcome.runs:
        if run.cost is not None:
            note(run.cost.unpriced)
    return CostParts(
        assistant=cost.eur if cost is not None else None,
        sim=local(outcome.sim_tokens, pins.sim_model),
        judge=local(outcome.judge_tokens, pins.judge_model),
        core_hours=run_cost_eur(outcome),
        unpriced=unpriced,
    )


def unpriced_local(pins: Pins, prices: PriceTable) -> list[str]:
    """The sim and judge models the console has no rate for, each once."""
    names = (pins.sim_model, pins.judge_model)
    return list(dict.fromkeys(n for n in names if n not in prices))
