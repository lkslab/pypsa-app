"""The decision call the ranker asks its questions through, as a callable.

The ranker's core is provider-neutral; this is the seam. `jev_decider` binds
the Jev client (`services/agent/jev.py`) for the seed task, which runs in the
tasks layer; `agent/figures.py` binds `agent.decide.decide()` (Jev first,
then the structured-output emulation) for the turn and event modes, since
the agent layer may not be imported from here (lkslab/pypsa-app#495).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Protocol

from pypsa_app.backend.services.agent.jev import ask_jev

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.decision import DecisionQuestion, DecisionResponse
    from pypsa_app.backend.schemas.turn import ModelConfig

__all__ = ["REQUEST_SECONDS", "Decider", "jev_decider"]

# One request of at most forty short questions; the sector annotation allows
# sixty for forty heavier ones.
REQUEST_SECONDS: Final = 20.0


class Decider(Protocol):
    """Answer one batch of questions over `state`."""

    async def __call__(
        self, state: str, questions: dict[str, DecisionQuestion]
    ) -> DecisionResponse: ...


def jev_decider(config: ModelConfig, *, seconds: float = REQUEST_SECONDS) -> Decider:
    """A decider over the Jev endpoint `config` names; `JevError` propagates."""

    async def ask(
        state: str, questions: dict[str, DecisionQuestion]
    ) -> DecisionResponse:
        return await ask_jev(config, state, questions, seconds=seconds)

    return ask
