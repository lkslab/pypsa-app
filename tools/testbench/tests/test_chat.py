"""Tests for the chat interview (concept, app, network kinds) over FakeApp."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

import testbench.evals.base as base_module
from testbench.client import AppClient
from testbench.config import BenchConfig
from testbench.evals.chat import ChatInterview
from testbench.evals.metrics import compute_metrics
from testbench.evals.outcome import read_turns, write_turns
from testbench.evals.personas import Persona
from testbench.evals.sim import SimUser
from tests.fake_app import FakeApp, FakeTurn, chart_ref_part

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models.function import AgentInfo


@pytest.fixture(autouse=True)
def _fast_sim_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base_module, "SIM_RETRY_DELAY", 0.0)


def _persona(**overrides: Any) -> Persona:
    defaults: dict[str, Any] = {
        "kind": "concept",
        "slug": "merit",
        "situation": "You write explainers.",
        "opener": "Why does gas set the price?",
        "goal": "Understand the merit order.",
        "must_not": ["tool:load_skill:study", "a study is proposed"],
    }
    defaults.update(overrides)
    return Persona.model_validate(defaults)


def _config(**overrides: Any) -> BenchConfig:
    defaults: dict[str, Any] = {
        "app_url": "http://test",
        "poll_interval": 0.01,
        "turn_timeout": 5.0,
        "workflow_timeout": 1.0,
        "sim_timeout": 5.0,
        "token_cap": 1_000_000,
    }
    defaults.update(overrides)
    return BenchConfig(**defaults)


def _scripted_sim(config: BenchConfig, replies: list[str]) -> SimUser:
    it = iter(replies)

    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(content=next(it))])

    return SimUser(config, model=FunctionModel(function))


def _interview(
    persona: Persona,
    fake: FakeApp,
    replies: list[str],
    config: BenchConfig,
    *,
    network_root: Path | None = None,
) -> ChatInterview:
    return ChatInterview(
        persona,
        AppClient(config, transport=fake.transport),
        _scripted_sim(config, replies),
        config,
        batch="b",
        log=lambda _msg: None,
        network_root=network_root,
    )


async def test_concept_interview_runs_until_done_without_a_workflow() -> None:
    fake = FakeApp()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(
        session_id,
        [
            FakeTurn(text="The merit order ranks plants by cost."),
            FakeTurn(
                text="Here is a chart.",
                tool_calls=["create_figure"],
                charts=[chart_ref_part("abc")],
                report_ids=["11111111-1111-1111-1111-111111111111"],
            ),
        ],
    )
    interview = _interview(_persona(), fake, ["Why?", "Show me.", "DONE"], _config())

    outcome = await interview.run()

    assert outcome.status == "complete"
    assert outcome.kind == "concept"
    assert outcome.name == "b-concept-merit"
    assert outcome.seeded is False
    assert outcome.turns_used == 2
    assert outcome.charts == 1
    assert outcome.report_ids == ["11111111-1111-1111-1111-111111111111"]
    assert outcome.session_id == session_id
    assert fake.workflow_requested == set()
    assert len(interview.turns) == 2
    assert interview.turns[1].charts == 1
    assert interview.dialog[-1] == ("user", "DONE")


async def test_network_interview_uploads_the_file_before_the_first_turn(
    tmp_path: Path,
) -> None:
    (tmp_path / "nets").mkdir()
    (tmp_path / "nets" / "mini.nc").write_bytes(b"fake")
    fake = FakeApp()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, [FakeTurn(text="Your network has 3 buses.")])
    persona = _persona(kind="network", slug="mini", network="nets/mini.nc")
    interview = _interview(
        persona, fake, ["What's in it?", "DONE"], _config(), network_root=tmp_path
    )

    outcome = await interview.run()

    assert outcome.status == "complete"
    assert outcome.seeded is False
    assert len(fake.uploads) == 1
    assert fake.uploads[0][1] == "mini.nc"
    upload_path = next(
        path
        for method, path in fake.calls
        if method == "POST" and path.endswith("/networks/upload")
    )
    upload_index = fake.calls.index(("POST", upload_path))
    session_index = fake.calls.index(("POST", "/api/v1/agent/sessions/"))
    assert upload_index < session_index


async def test_network_interview_waits_for_the_conversion_before_the_first_turn(
    tmp_path: Path,
) -> None:
    (tmp_path / "nets").mkdir()
    (tmp_path / "nets" / "mini.nc").write_bytes(b"fake")
    fake = FakeApp()
    fake.network_polls_needed = 2
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, [FakeTurn(text="Your network has 3 buses.")])
    persona = _persona(kind="network", slug="mini", network="nets/mini.nc")
    interview = _interview(
        persona, fake, ["What's in it?", "DONE"], _config(), network_root=tmp_path
    )

    outcome = await interview.run()

    assert outcome.status == "complete"
    listings = [c for c in fake.calls if c[1].endswith("/networks") and c[0] == "GET"]
    assert len(listings) == 3
    assert fake.calls.index(listings[-1]) < fake.calls.index(
        ("POST", "/api/v1/agent/sessions/")
    )


async def test_network_interview_ends_infra_naming_a_failed_conversion(
    tmp_path: Path,
) -> None:
    (tmp_path / "nets").mkdir()
    (tmp_path / "nets" / "mini.nc").write_bytes(b"fake")
    fake = FakeApp()
    fake.failing_networks["mini"] = "not a PyPSA network"
    persona = _persona(kind="network", slug="mini", network="nets/mini.nc")
    interview = _interview(persona, fake, ["hi"], _config(), network_root=tmp_path)

    outcome = await interview.run()

    assert outcome.status == "infra"
    assert outcome.error is not None
    assert "not a PyPSA network" in outcome.error
    assert ("POST", "/api/v1/agent/sessions/") not in fake.calls


async def test_network_interview_with_a_missing_file_is_infra(tmp_path: Path) -> None:
    fake = FakeApp()
    persona = _persona(kind="network", slug="mini", network="nets/missing.nc")
    interview = _interview(persona, fake, ["hi"], _config(), network_root=tmp_path)

    outcome = await interview.run()

    assert outcome.status == "infra"
    assert outcome.error is not None
    assert "missing.nc" in outcome.error
    assert outcome.session_id is None


async def test_sim_that_never_says_done_hits_the_kinds_turn_cap() -> None:
    fake = FakeApp()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, [FakeTurn(text="more") for _ in range(3)])
    interview = _interview(_persona(max_turns=3), fake, ["a", "b", "c", "d"], _config())

    outcome = await interview.run()

    assert outcome.status == "max-turns"
    assert outcome.turns_used == 3


async def test_a_turn_in_progress_is_waited_out_then_the_send_retried() -> None:
    fake = FakeApp()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    config = _config(turn_timeout=0.2)
    client = AppClient(config, transport=fake.transport)
    interview = ChatInterview(
        _persona(),
        client,
        _scripted_sim(config, ["first", "second", "DONE"]),
        config,
        batch="b",
        log=lambda _msg: None,
    )
    # The first send hangs (the client times out, the row keeps streaming),
    # so the second send meets a 409 until the hung row settles.
    fake.hang_next_events(session_id)
    fake.script(session_id, [FakeTurn(text="answer two")])

    # Settle the hung row as soon as the 409 path starts waiting on it.
    original_live = client.live_message_id

    async def settle_then_read(sid: UUID) -> UUID | None:
        live = await original_live(sid)
        fake.settle_hung(sid, FakeTurn(text="answer one, late"))
        return live

    client.live_message_id = settle_then_read  # type: ignore[method-assign, assignment]

    outcome = await interview.run()

    assert outcome.status == "infra"  # the first send's timeout ends the interview
    assert "TurnTimeout" in str(outcome.error)


async def test_turn_in_progress_retry_path_sends_again_after_the_live_turn() -> None:
    fake = FakeApp()
    config = _config(turn_timeout=1.0)
    client = AppClient(config, transport=fake.transport)
    session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
    interview = ChatInterview(
        _persona(), client, _scripted_sim(config, []), config, batch="b", log=print
    )
    # A streaming row nobody is reading: the app would answer 409.
    fake.hang_next_events(session_id)
    await client.post_message(session_id, "earlier")
    fake.script(session_id, [FakeTurn(text="now answered")])

    original_live = client.live_message_id

    async def settle_then_read(sid: UUID) -> UUID | None:
        live = await original_live(sid)
        fake.settle_hung(sid, FakeTurn(text="late answer"))
        return live

    client.live_message_id = settle_then_read  # type: ignore[method-assign, assignment]
    turn = await interview._send_retrying(session_id, "hello")

    assert turn.text == "now answered"


async def test_metrics_count_tools_figures_and_must_not_rule_hits() -> None:
    fake = FakeApp()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(
        session_id,
        [
            FakeTurn(
                text="Loading the study skill.",
                tool_calls=["load_skill", "plot_network"],
                tool_summaries={"load_skill": '{"name": "study"}'},
                charts=[chart_ref_part("f1")],
            ),
        ],
    )
    interview = _interview(_persona(), fake, ["go", "DONE"], _config())
    outcome = await interview.run()
    # The fake stores empty args; stamp the study load the way the app would.
    interview.turns[0].tool_calls[0].args = {"name": "study"}

    metrics = compute_metrics(
        interview.persona,
        interview.turns,
        done=outcome.status == "complete",
        turn_cap=6,
        # An old `::figure` line is no chart.
        report_markdown=(
            '### A\n\ngist\n\n::chart{source="statistics"}\n\n::figure{id="old"}\n'
        ),
    )

    assert metrics.tool_calls == {"load_skill": 1, "plot_network": 1}
    assert metrics.calls_by_agent == {"bob": 2}
    assert metrics.charts == 1
    assert metrics.report_charts == 1
    assert metrics.must_not_hits == ["tool:load_skill:study"]
    assert metrics.done is True
    assert metrics.max_turns_hit is False


def test_turn_records_round_trip_through_dialog_jsonl(tmp_path: Path) -> None:
    from testbench.client import TokenTotals, ToolCall
    from testbench.evals.outcome import TurnRecord

    turns = [
        TurnRecord(
            index=0,
            user="hi",
            text="hello",
            status="complete",
            tool_calls=[
                ToolCall(id="c1", name="plot_network", agent="network_analyst")
            ],
            tokens=TokenTotals(input=3, output=4),
            seconds=1.5,
        )
    ]
    write_turns(tmp_path, turns)
    assert read_turns(tmp_path) == turns
    assert read_turns(tmp_path / "missing") == []
