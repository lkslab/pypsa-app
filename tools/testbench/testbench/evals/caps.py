"""The per-batch token and EUR cap ledger."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

if TYPE_CHECKING:
    from testbench.evals.outcome import Outcome
    from testbench.evals.pricing import CostParts


class CapSpend(BaseModel):
    """What a batch has spent so far."""

    tokens: int
    eur: float


class BatchCaps:
    """Sums finished interviews against a token cap and an EUR cap."""

    def __init__(self, token_cap: int | None, eur_cap: float | None) -> None:
        self.token_cap = token_cap
        self.eur_cap = eur_cap
        self._tokens = 0
        self._eur = 0.0

    def add(self, outcome: Outcome, cost: CostParts) -> None:
        """Count a finished interview; cache tokens and unpriced parts stay out."""
        for t in (outcome.tokens, outcome.sim_tokens, outcome.judge_tokens):
            self._tokens += t.input + t.output
        self._eur += cost.total() or 0.0

    def crossed(self) -> Literal["token", "EUR"] | None:
        """The cap the spend has reached, token first, or None."""
        if self.token_cap is not None and self._tokens >= self.token_cap:
            return "token"
        if self.eur_cap is not None and self._eur >= self.eur_cap:
            return "EUR"
        return None

    def spent(self) -> CapSpend:
        return CapSpend(tokens=self._tokens, eur=self._eur)
