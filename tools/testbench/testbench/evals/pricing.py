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
    """Price an outcome's assistant, sim and judge tokens at the pinned models."""
    unpriced: list[str] = []

    def part(tokens: TokenTotals, model: str) -> float | None:
        eur = price_tokens(tokens, model, prices)
        if eur is None and model not in unpriced:
            unpriced.append(model)
        return eur

    return CostParts(
        assistant=part(outcome.tokens, pins.assistant_model),
        sim=part(outcome.sim_tokens, pins.sim_model),
        judge=part(outcome.judge_tokens, pins.judge_model),
        core_hours=run_cost_eur(outcome),
        unpriced=unpriced,
    )


def unpriced_models(pins: Pins, prices: PriceTable) -> list[str]:
    """The pinned models the table has no price for, each once."""
    names = (pins.assistant_model, pins.sim_model, pins.judge_model)
    return list(dict.fromkeys(n for n in names if n not in prices))
