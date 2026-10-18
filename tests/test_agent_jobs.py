"""The agent's detached turn jobs, against a fake push sink."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest

import pypsa_app.backend.agent.jobs as jobs_module
from agent_contract.schemas import PushAck, PushBatch, TitlePlan, TurnRequest
from pypsa_app.backend.agent.jobs import Jobs, run_turn_job
from pypsa_app.backend.agent.main import create_app
from pypsa_app.backend.agent.push import PushSink
from runner.percall.runtime import ProcessRuntime
from tests.helpers.agent_asgi import StreamingASGITransport
from tests.helpers.agent_push import FakeSink, failing, gone

type Script = Callable[[], AsyncIterator[tuple[str, dict[str, Any]]]]


def _uid(name: str) -> str:
    """A stable UUID string for a readable name."""
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, name))


def _body(message_id: str = "m1", **overrides: object) -> dict[str, Any]:
    return {
        "session_id": _uid("s1"),
        "message_id": _uid(message_id),
        "user_id": _uid("u1"),
        "prompt": "hi",
        "roles": {"chat": {"model": "m", "api_key": "k", "base_url": "http://llm"}},
        "app": {"base_url": "http://app", "turn_token": "tok"},
        "timeout": 30.0,
        **overrides,
    }


def _request(message_id: str = "m1", **overrides: object) -> TurnRequest:
    return TurnRequest.model_validate(_body(message_id, **overrides))


def _script(
    monkeypatch: pytest.MonkeyPatch,
    events: list[tuple[str, dict[str, Any]]],
    *,
    hold: asyncio.Event | None = None,
) -> None:
    """Make `turn_events` yield `events`, wait on `hold`, then yield `done`."""

    async def fake(turn: Any, deps: Any) -> AsyncIterator[Any]:
        for event in events:
            yield event
        if hold is not None:
            await hold.wait()
        yield ("done", {})

    monkeypatch.setattr(jobs_module, "turn_events", fake)


def _start(jobs: Jobs, request: TurnRequest, sink: PushSink) -> bool:
    return jobs.start(request.message_id, run_turn_job(request, None, sink))


async def _settled(jobs: Jobs) -> None:
    while jobs._jobs:  # noqa: ASYNC110 polling a plain list
        await asyncio.sleep(0.005)


async def _wait_for(predicate: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not predicate():  # noqa: ASYNC110 polling a plain list
            await asyncio.sleep(0.005)


_RUN = [
    ("text-delta", {"delta": "Good "}),
    ("text-delta", {"delta": "day"}),
    ("tool-call", {"id": "t1", "name": "list_networks"}),
    ("usage", {"requests": 1}),
]


async def test_a_job_pushes_numbered_events_ending_in_one_final_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _script(monkeypatch, _RUN)
    sink = FakeSink()
    jobs = Jobs()

    assert _start(jobs, _request(), sink) is True
    await _settled(jobs)

    assert sink.events == [
        (1, "text-delta"),
        (2, "tool-call"),
        (3, "usage"),
    ]
    assert sink.final == "complete"
    assert [b.final for b in sink.batches].count("complete") == 1
    assert sink.batches[-1].final == "complete"


async def test_events_flow_to_the_sink_while_the_run_is_still_going(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hold = asyncio.Event()
    _script(monkeypatch, _RUN, hold=hold)
    sink = FakeSink()
    jobs = Jobs()
    _start(jobs, _request(), sink)

    # Only the pusher's started flush loop delivers before the final batch.
    await _wait_for(lambda: len(sink.events) == 3)
    assert sink.final is None
    hold.set()
    await _settled(jobs)
    assert sink.final == "complete"


async def test_the_same_message_id_is_refused_while_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hold = asyncio.Event()
    _script(monkeypatch, _RUN, hold=hold)
    jobs = Jobs()

    assert _start(jobs, _request(), FakeSink()) is True
    assert _start(jobs, _request(), FakeSink()) is False
    hold.set()
    await _settled(jobs)
    assert _start(jobs, _request(), FakeSink()) is True
    await _settled(jobs)


async def test_an_error_event_makes_the_outcome_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _script(monkeypatch, [("error", {"kind": "provider", "message": "boom"})])
    sink = FakeSink()
    jobs = Jobs()
    _start(jobs, _request(), sink)
    await _settled(jobs)

    assert sink.final == "error"
    assert (1, "error") in sink.events


async def test_a_cancel_ack_stops_the_run_with_a_cancelled_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _script(monkeypatch, _RUN, hold=asyncio.Event())

    def behavior(batch: PushBatch, attempt: int) -> PushAck | None:
        top = batch.events[-1].seq if batch.events else 0
        return PushAck(acked_seq=top, cancel=bool(batch.events))

    sink = FakeSink(behavior)
    jobs = Jobs()
    _start(jobs, _request(), sink)
    await asyncio.wait_for(_settled(jobs), 5)

    assert sink.final == "cancelled"
    final = sink.batches[-1]
    error = final.events[-1]
    assert error.event == "error"
    assert error.data == {"kind": "cancelled", "message": "Turn cancelled"}


async def test_the_timeout_pushes_a_timeout_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _script(monkeypatch, _RUN, hold=asyncio.Event())
    sink = FakeSink()
    jobs = Jobs()
    _start(jobs, _request(timeout=0.1), sink)
    await asyncio.wait_for(_settled(jobs), 5)

    assert sink.final == "error"
    error = sink.batches[-1].events[-1]
    assert error.event == "error"
    assert error.data == {"kind": "timeout", "message": "Turn timed out"}


async def test_push_gone_ends_the_job_without_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _script(monkeypatch, _RUN, hold=asyncio.Event())
    sink = FakeSink(gone)
    jobs = Jobs()
    _start(jobs, _request(), sink)
    await asyncio.wait_for(_settled(jobs), 5)

    assert len(sink.batches) == 1
    assert sink.final is None


async def test_a_failing_sink_is_retried_and_the_final_batch_lands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("pypsa_app.backend.agent.push.BACKOFF_START", 0.01)
    _script(monkeypatch, _RUN)
    sink = FakeSink(failing(3))
    jobs = Jobs()
    _start(jobs, _request(), sink)
    await asyncio.wait_for(_settled(jobs), 5)

    assert sink.final == "complete"
    assert [s for s, _ in sink.events] == [1, 2, 3]


async def test_a_completed_turn_pushes_the_proposed_title_before_the_final_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _script(monkeypatch, _RUN)
    seen: list[tuple[TitlePlan, str]] = []

    async def fake_title(
        plan: TitlePlan, roles: object, text: str, **kwargs: object
    ) -> dict[str, Any]:
        seen.append((plan, text))
        return {"session_title": "Storage", "project_name": None}

    monkeypatch.setattr(jobs_module, "title_turn", fake_title)
    sink = FakeSink()
    jobs = Jobs()
    plan = {"kind": "first", "user_text": "hi"}
    _start(jobs, _request(title=plan), sink)
    await _settled(jobs)

    assert seen[0][1] == "Good day"
    assert sink.events[-1] == (4, "title")
    assert sink.batches[-1].final == "complete"


async def test_titling_is_bounded_and_never_blocks_the_final_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _script(monkeypatch, _RUN)
    monkeypatch.setattr(jobs_module, "TITLE_TIMEOUT", 0.05)

    async def hang(*args: object, **kwargs: object) -> None:
        await asyncio.sleep(60)

    monkeypatch.setattr(jobs_module, "title_turn", hang)
    sink = FakeSink()
    jobs = Jobs()
    _start(jobs, _request(title={"kind": "first", "user_text": "hi"}), sink)
    await asyncio.wait_for(_settled(jobs), 5)

    assert sink.final == "complete"
    assert "title" not in [e for _, e in sink.events]


async def test_a_turn_without_text_is_not_titled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _script(monkeypatch, [("tool-call", {"id": "t"})])

    async def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError

    monkeypatch.setattr(jobs_module, "title_turn", fail)
    sink = FakeSink()
    jobs = Jobs()
    _start(jobs, _request(title={"kind": "first", "user_text": "hi"}), sink)
    await _settled(jobs)

    assert sink.final == "complete"


async def test_draining_awaits_inflight_jobs_then_cancels_past_the_grace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    quick = asyncio.Event()
    stuck = asyncio.Event()
    streams = {_uid("m-quick"): quick, _uid("m-stuck"): stuck}

    async def fake(turn: Any, deps: Any) -> AsyncIterator[Any]:
        yield ("tool-call", {"id": str(turn.message_id)})
        await streams[str(turn.message_id)].wait()
        yield ("done", {})

    monkeypatch.setattr(jobs_module, "turn_events", fake)
    sinks = {"m-quick": FakeSink(), "m-stuck": FakeSink()}
    jobs = Jobs()
    for name, sink in sinks.items():
        _start(jobs, _request(name), sink)
    await _wait_for(lambda: all(s.batches for s in sinks.values()))

    drain = asyncio.create_task(jobs.drain(0.3))
    await _wait_for(lambda: jobs.draining)
    quick.set()
    await asyncio.wait_for(drain, 5)

    assert sinks["m-quick"].final == "complete"
    assert sinks["m-stuck"].final is None
    assert not jobs._jobs


async def _served(sink: PushSink) -> tuple[Any, httpx.AsyncClient]:
    app = create_app(runtime=ProcessRuntime(), sink_factory=lambda url, token: sink)
    client = httpx.AsyncClient(
        transport=StreamingASGITransport(app), base_url="http://agent"
    )
    return app, client


async def test_post_turns_returns_202_and_the_job_survives_the_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hold = asyncio.Event()
    _script(monkeypatch, _RUN, hold=hold)
    sink = FakeSink()
    app, client = await _served(sink)
    async with app.router.lifespan_context(app):
        response = await client.post("/turns", json=_body())
        assert response.status_code == 202
        assert response.json() == {"accepted": True}
        await client.aclose()

        await _wait_for(lambda: bool(sink.batches))
        assert sink.final is None
        hold.set()
        await _wait_for(lambda: sink.final is not None)

    assert sink.final == "complete"


async def test_post_turns_reports_a_duplicate_as_not_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hold = asyncio.Event()
    _script(monkeypatch, _RUN, hold=hold)
    app, client = await _served(FakeSink())
    async with app.router.lifespan_context(app):
        first = await client.post("/turns", json=_body())
        second = await client.post("/turns", json=_body())
        hold.set()
        await _settled(app.state.jobs)

    assert first.json() == {"accepted": True}
    assert second.status_code == 202
    assert second.json() == {"accepted": False}
    await client.aclose()


async def test_post_turns_is_refused_while_draining(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _script(monkeypatch, _RUN)
    app, client = await _served(FakeSink())
    async with app.router.lifespan_context(app):
        app.state.jobs.draining = True
        response = await client.post("/turns", json=_body())

    assert response.status_code == 503
    await client.aclose()


async def test_shutdown_drains_running_turns_without_a_terminal_push(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_DRAIN_GRACE", "0.1")
    _script(monkeypatch, _RUN, hold=asyncio.Event())
    sink = FakeSink()
    app, client = await _served(sink)
    async with app.router.lifespan_context(app):
        await client.post("/turns", json=_body())
        await _wait_for(lambda: bool(sink.batches))

    assert app.state.jobs.draining
    assert sink.final is None
    await client.aclose()


def _usage_messages(tokens: int) -> list[dict[str, Any]]:
    """A turn's `history` payload ending in a response of `tokens` context."""
    return [
        {
            "kind": "request",
            "parts": [{"part_kind": "user-prompt", "content": "hi"}],
        },
        {
            "kind": "response",
            "parts": [{"part_kind": "text", "content": "Good day"}],
            "usage": {"input_tokens": tokens, "output_tokens": 0},
        },
    ]


def _compaction_run(tokens: int) -> list[tuple[str, dict[str, Any]]]:
    return [
        ("text-delta", {"delta": "Good day"}),
        ("history", {"messages": _usage_messages(tokens)}),
        ("usage", {"requests": 1}),
    ]


def _summarizer(
    monkeypatch: pytest.MonkeyPatch, answer: str | None = "SUM"
) -> list[list[Any]]:
    """Replace the summarizer, returning the message lists it was asked for."""
    calls: list[list[Any]] = []

    async def fake(roles: object, messages: list[Any], **kwargs: object) -> str | None:
        calls.append(messages)
        return answer

    monkeypatch.setattr(jobs_module, "summarize", fake)
    monkeypatch.setattr(jobs_module, "COMPACT_AT_TOKENS", 100)
    return calls


_PRIOR = [{"kind": "text", "role": "user", "content": "earlier"}]


async def test_an_oversized_turn_pushes_a_compaction_before_the_final_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _script(monkeypatch, _compaction_run(500))
    calls = _summarizer(monkeypatch)
    sink = FakeSink()
    jobs = Jobs()
    _start(jobs, _request(history=_PRIOR), sink)
    await _settled(jobs)

    assert sink.events[-1] == (4, "compaction")
    batch = next(e for b in sink.batches for e in b.events if e.event == "compaction")
    assert batch.data == {"summary": "SUM"}
    assert sink.batches[-1].final == "complete"
    # exactly the history before this turn's prompt
    assert len(calls) == 1
    assert len(calls[0]) == 1
    assert calls[0][0].parts[0].content == "earlier"


async def test_a_turn_under_the_threshold_is_not_compacted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _script(monkeypatch, _compaction_run(50))
    calls = _summarizer(monkeypatch)
    sink = FakeSink()
    jobs = Jobs()
    _start(jobs, _request(history=_PRIOR), sink)
    await _settled(jobs)

    assert calls == []
    assert "compaction" not in [e for _, e in sink.events]


@pytest.mark.parametrize(
    "history",
    [[], [{"kind": "summary", "content": "old"}]],
    ids=["empty", "summary-only"],
)
async def test_history_without_a_message_pushes_no_compaction(
    monkeypatch: pytest.MonkeyPatch, history: list[dict[str, Any]]
) -> None:
    _script(monkeypatch, _compaction_run(500))
    calls = _summarizer(monkeypatch)
    sink = FakeSink()
    jobs = Jobs()
    _start(jobs, _request(history=history), sink)
    await _settled(jobs)

    assert calls == []
    assert "compaction" not in [e for _, e in sink.events]


async def test_an_error_turn_is_not_compacted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _script(
        monkeypatch,
        [*_compaction_run(500), ("error", {"kind": "provider", "message": "boom"})],
    )
    calls = _summarizer(monkeypatch)
    sink = FakeSink()
    jobs = Jobs()
    _start(jobs, _request(history=_PRIOR), sink)
    await _settled(jobs)

    assert sink.final == "error"
    assert calls == []


async def test_a_cancelled_turn_is_not_compacted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _script(monkeypatch, _compaction_run(500), hold=asyncio.Event())
    calls = _summarizer(monkeypatch)

    def behavior(batch: PushBatch, attempt: int) -> PushAck | None:
        top = batch.events[-1].seq if batch.events else 0
        return PushAck(acked_seq=top, cancel=bool(batch.events))

    sink = FakeSink(behavior)
    jobs = Jobs()
    _start(jobs, _request(history=_PRIOR), sink)
    await asyncio.wait_for(_settled(jobs), 5)

    assert sink.final == "cancelled"
    assert calls == []


async def test_compaction_is_bounded_and_never_blocks_the_final_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _script(monkeypatch, _compaction_run(500))
    _summarizer(monkeypatch)
    monkeypatch.setattr(jobs_module, "COMPACTION_TIMEOUT", 0.05)

    async def hang(*args: object, **kwargs: object) -> None:
        await asyncio.sleep(60)

    monkeypatch.setattr(jobs_module, "summarize", hang)
    sink = FakeSink()
    jobs = Jobs()
    _start(jobs, _request(history=_PRIOR), sink)
    await asyncio.wait_for(_settled(jobs), 5)

    assert sink.final == "complete"
    assert "compaction" not in [e for _, e in sink.events]
