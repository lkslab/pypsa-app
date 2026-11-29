"""The loop's SSE events: the instructions that reach the model request."""

import logging
from dataclasses import replace

import pytest
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pypsa_app.backend.agent.knowledge_tools import card_index
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.schemas.turn import (
    ArmedMonitor,
    MonitorContext,
)
from pypsa_app.backend.services.agent.turn_sink import (
    Usage,
)
from tests.backend.agent.loop.helpers import SESSION_ID, _exec_request, _request
from tests.support.agent import collect_events
from tests.support.agent_llm import patch_build_model
from tests.support.knowledge import fixture_knowledge


async def test_retrieval_discipline_reaches_the_model_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    request = _request()
    request = replace(request, knowledge=fixture_knowledge())
    await collect_events(request)

    assert received
    assert "Retrieval discipline" in received[0][-1].instructions


async def test_card_index_is_byte_stable_across_turns_of_a_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The index closes the cached prefix, so a second turn must not move it."""
    seen: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        seen.append(messages[-1].instructions)
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    for prompt in ("list my networks", "and the topics?"):
        await collect_events(replace(_request(prompt), knowledge=fixture_knowledge()))

    assert len(seen) == 2
    first, second = seen
    block = card_index(fixture_knowledge())
    end = first.index(block) + len(block)
    assert second.index(block) + len(block) == end
    assert first[:end] == second[:end]


async def test_root_instructions_reach_every_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The root prose and the skill catalog are always on."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_request())
    await collect_events(_exec_request())

    assert len(received) == 2
    for messages in received:
        assert "PyPSA study consultant" in messages[-1].instructions
        assert "Skills you load yourself with `load_skill`" in messages[-1].instructions
        assert "- study:" in messages[-1].instructions


async def test_first_request_orders_primary_opening_before_the_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_request())

    instructions = received[0][-1].instructions
    assert instructions is not None
    opening = instructions.index(TREE.primary.splitlines()[0])
    catalog_idx = instructions.index(TREE.render("skill-catalog"))
    assert opening < catalog_idx


async def test_study_instructions_reach_the_model_request_when_study_skill_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request(skills=["study"]))

    assert received
    instructions = received[0][-1].instructions
    assert "check_study" in instructions
    assert "submit_bundle" in instructions


async def test_study_instructions_absent_in_light_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The study body stays off without the skill, even with a project."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request())

    assert received
    instructions = received[0][-1].instructions
    assert "check_study" not in instructions
    assert "submit_bundle" not in instructions


async def test_unknown_skill_is_dropped_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A stale skill name runs as if the request had no skills."""
    received: list[list] = []
    infos: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        infos.append(info)
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    with caplog.at_level(logging.WARNING, logger="pypsa_app.backend.agent.loop"):
        events = await collect_events(_request(skills=["gone"]))

    assert "submit_bundle" not in received[0][-1].instructions
    assert "submit_bundle" not in {t.name for t in infos[0].function_tools}
    assert isinstance(events[-1], Usage)
    record = next(r for r in caplog.records if r.levelno == logging.WARNING)
    assert record.session_id == str(SESSION_ID)
    assert record.skill == "gone"


async def test_monitor_instructions_reach_the_model_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The armed list and the settled notes both land in the model's
    instructions, in the wording `monitor_instructions` renders."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = _request(
        monitors=MonitorContext(
            armed=[
                ArmedMonitor(
                    id="mon-1",
                    kind="run",
                    subject_id="run-1",
                    name="a.yaml",
                    started_at="2026-01-01T00:00:00",
                    deadline=None,
                ),
                ArmedMonitor(
                    id="mon-2",
                    kind="clone",
                    subject_id="project-1",
                    name="workflow clone",
                    started_at="2026-01-01T00:05:00",
                    deadline="2026-01-01T00:35:00",
                ),
            ],
            notes=["Monitor mon-3 on run b.yaml (run-2) cleared: CANCELLED."],
        )
    )
    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(request)

    assert received
    instructions = received[0][-1].instructions
    assert (
        "Armed monitors, already waking this session, never re-arm one "
        "(a listed live run allows one `get_run_status` read per turn):"
    ) in instructions
    # A monitor's own kind renders, not a word hardcoded regardless of it, so
    # a task monitor is never read as a run.
    assert "run a.yaml, id run-1, monitor mon-1" in instructions
    assert "armed 2026-01-01T00:00:00, deadline none" in instructions
    assert "clone workflow clone, id project-1, monitor mon-2" in instructions
    assert "armed 2026-01-01T00:05:00, deadline 2026-01-01T00:35:00" in instructions
    assert "Since your last turn:" in instructions
    assert "Monitor mon-3 on run b.yaml (run-2) cleared: CANCELLED." in instructions


async def test_monitor_instructions_empty_without_a_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No `monitors` block on the request renders no monitor instructions."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_request())

    assert received
    instructions = received[0][-1].instructions
    assert "Armed monitors" not in instructions
    assert "Since your last turn" not in instructions
