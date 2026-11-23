"""Prompt evals: does a real model follow the figure rule of the charts family?"""

from typing import Any

import httpx

from pypsa_app.backend.models import Project
from tests.evals.turns import TurnEvent, create_session, events_named, post_turn

FIGURE_QUESTION = "Which carriers emit the system's CO₂, and how much?"
PLAIN_QUESTION = "How many buses does the network have?"


def _chart_refs(events: list[TurnEvent]) -> list[dict[str, Any]]:
    return [
        frame["part"]
        for frame in events_named(events, "part")
        if frame["part"]["type"] == "chart-ref"
    ]


async def test_figure_shaped_question_points_at_one_figure(
    http: httpx.AsyncClient, project: Project
) -> None:
    session_id = await create_session(http, str(project.id))
    events = await post_turn(http, session_id, FIGURE_QUESTION)

    errors = events_named(events, "error")
    assert not errors, f"turn errored: {errors}"
    refs = _chart_refs(events)
    assert len(refs) == 1, f"expected exactly one chart-ref part, got {len(refs)}"


async def test_plain_question_places_no_figure(
    http: httpx.AsyncClient, project: Project
) -> None:
    session_id = await create_session(http, str(project.id))
    events = await post_turn(http, session_id, PLAIN_QUESTION)

    errors = events_named(events, "error")
    assert not errors, f"turn errored: {errors}"
    refs = _chart_refs(events)
    assert not refs, f"expected no chart-ref part, got {len(refs)}"


async def test_repeated_question_does_not_repeat_the_figure(
    http: httpx.AsyncClient, project: Project
) -> None:
    session_id = await create_session(http, str(project.id))
    await post_turn(http, session_id, FIGURE_QUESTION)
    events = await post_turn(http, session_id, FIGURE_QUESTION)

    errors = events_named(events, "error")
    assert not errors, f"second turn errored: {errors}"
    refs = _chart_refs(events)
    assert not refs, f"expected no chart-ref part on the repeat, got {len(refs)}"
