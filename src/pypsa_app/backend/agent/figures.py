"""The figure ranker as a turn runs it: the decision call bound to the
turn's roles, and the request a turn makes (lkslab/pypsa-app#495).

The ranker's core and orchestration live in `services/agent/figures/`,
below this layer; this module binds `agent.decide.decide()` (Jev when the
decision role is a decision model, the structured-output emulation
otherwise) and reads the turn's input. A turn without a decision role asks
no provider: its plain turns stay silent, its event turns fall back to the
prior.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.agent.decide import DecisionRequest, decide
from pypsa_app.backend.schemas.turn import role_config
from pypsa_app.backend.services.agent.figures.rank import RankRequest

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pypsa_app.backend.schemas.decision import DecisionQuestion, DecisionResponse
    from pypsa_app.backend.schemas.turn import ModelConfig
    from pypsa_app.backend.services.agent.figures.provider import Decider
    from pypsa_app.backend.services.agent.turn_input import TurnInput

__all__ = ["turn_decider", "turn_request"]


def turn_decider(
    roles: Mapping[str, ModelConfig], *, subject_id: str
) -> tuple[Decider | None, str]:
    """The decision call for a turn with `roles`, and the provider's name for
    the log; none when no decision role is set."""
    if "decision" not in roles:
        return None, "none"
    model = role_config(roles, "decision")
    provider = "jev" if model.kind == "decision" else "emulation"
    chat = roles.get("chat")
    fallback = chat if model.kind == "decision" and chat is not None else None

    async def ask(
        state: str, questions: dict[str, DecisionQuestion]
    ) -> DecisionResponse:
        return await decide(
            DecisionRequest(
                model=model,
                fallback=fallback,
                state=state,
                questions=questions,
                subject_id=subject_id,
            )
        )

    return ask, provider


def turn_request(turn: TurnInput) -> RankRequest | None:
    """The decision this turn makes, or None when the project holds nothing
    to draw. An event turn (a run finished) decides over the run's networks;
    a turn on which the study's countries settled or moved, or its scope
    settled, over its input plots; a plain turn over the newest solved
    networks and the input plots."""
    if not turn.figures_possible:
        return None
    decider, provider = turn_decider(
        turn.roles, subject_id=f"figures:{turn.session_id}"
    )
    if turn.event_run_ids:
        runs = ", ".join(turn.event_run_ids)
        return RankRequest(
            project_id=turn.project_id,
            mode="event",
            session_id=turn.session_id,
            message_id=turn.message_id,
            trigger=f"run {runs} finished",
            networks=turn.event_networks or None,
            decider=decider,
            provider=provider,
            new_network=bool(turn.event_networks),
            with_inputs=False,
        )
    if turn.figures_trigger == "countries":
        # The study settled where it models: a breakpoint for its input maps,
        # which frame those countries now (lkslab/pypsa-app#496).
        return RankRequest(
            project_id=turn.project_id,
            mode="event",
            session_id=turn.session_id,
            message_id=turn.message_id,
            trigger="the study settled its countries: "
            + ", ".join(turn.figures_countries),
            networks=(),
            decider=decider,
            provider=provider,
        )
    if turn.figures_trigger == "scope":
        # The scope is whole: the interview is over and a bundle comes next, a
        # breakpoint for the input plots of what it will model.
        return RankRequest(
            project_id=turn.project_id,
            mode="event",
            session_id=turn.session_id,
            message_id=turn.message_id,
            trigger="the study's scope is settled, a bundle comes next",
            networks=(),
            decider=decider,
            provider=provider,
        )
    return RankRequest(
        project_id=turn.project_id,
        mode="turn",
        session_id=turn.session_id,
        message_id=turn.message_id,
        decider=decider,
        provider=provider,
    )
