"""`TurnSink`: the part fold, the live frames before the commit, the session
frames after it, and the terminal writes."""

from __future__ import annotations

import asyncio
import threading
import uuid
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from sqlalchemy import event, select

from pypsa_app.backend import jobs
from pypsa_app.backend.database import get_engine
from pypsa_app.backend.models import (
    AgentMessage,
    AgentRun,
    AgentSession,
    Job,
    MessageStatus,
    Project,
    StorePublishRequest,
    Study,
    TitleSource,
    utcnow,
)
from pypsa_app.backend.schemas.agent import (
    LOAD_TOOL_NAME,
    AgentMessageParts,
    ChangeCardPart,
    ChartPart,
    CompactionPart,
    MessageFailure,
    ReportRefPart,
    TextPart,
    ToolCallPart,
)
from pypsa_app.backend.schemas.session_events import (
    WIRE_FRAME,
    MessageFrame,
    MonitorsFrame,
    PartFrame,
    ProjectFrame,
    SessionFrame,
    TextDeltaFrame,
    ToolResultFrame,
    WireFrame,
)
from pypsa_app.backend.services.agent import turn_sink
from pypsa_app.backend.services.agent.announce import (
    announce_messages,
    announce_turn_opened,
)
from pypsa_app.backend.services.agent.session_log import MemorySessionLog
from pypsa_app.backend.services.agent.status import settle_message
from pypsa_app.backend.services.agent.turn_sink import (
    Compacted,
    DelegationEnd,
    Failed,
    History,
    MonitorsChanged,
    NewPart,
    StudyReviewWrite,
    TextDelta,
    TitleProposed,
    ToolResult,
    TurnSink,
    interrupt_turn,
    place,
)
from pypsa_app.backend.services.metering.llm import (
    MeteringTransport,
    UsageContext,
    usage_context,
)
from tests.support.agent import session_frames
from tests.support.agent_monitors import add_run, add_session, arm_run
from tests.support.settings import settings_override
from tests.support.study import study_for
from tests.support.users import add_project, add_user
from tests.support.waiting import async_wait_for

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

WINDOW = 0.01
CHART_ID = "11111111-1111-1111-1111-111111111111"
REPORT_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


def _call(call_id: str = "c1", **fields: Any) -> NewPart:
    return NewPart(
        ToolCallPart(type="tool-call", id=call_id, name="t", args={}, **fields)
    )


def _chart(title: str = "Capacity", networks: tuple[str, ...] = ("n1",)) -> ChartPart:
    return ChartPart.model_validate(
        {
            "type": "chart",
            "project_id": CHART_ID,
            "definition": {
                "source": "statistics",
                "form": "bar",
                "query": {"metric": "optimal_capacity"},
                "networks": list(networks),
            },
            "title": title,
        }
    )


def _ref(name: str = "Report") -> ReportRefPart:
    return ReportRefPart(type="report-ref", report_id=REPORT_ID, name=name)


async def _metered_request(turn: _Turn) -> None:
    """One model request through the metering hook, as the turn's loop makes it."""
    usage = {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}
    body = {"model": "m", "usage": usage}

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    transport = MeteringTransport(httpx.MockTransport(handler))
    ctx = UsageContext(turn.user.id, turn.project.id, turn.id)
    url = "http://llm.test/v1/chat/completions"
    async with httpx.AsyncClient(transport=transport) as client:
        with usage_context(ctx):
            await client.post(url, json={"model": "m"})


class _Turn:
    """A streaming assistant row answering a user prompt, with its open job."""

    def __init__(self, db: Session) -> None:
        self.user = add_user(db)
        self.project: Project = add_project(db, self.user)
        self.session: AgentSession = add_session(db, self.user, self.project)
        prompt = AgentMessage(
            session_id=self.session.id,
            role="user",
            parts={"version": 1, "parts": [{"type": "text", "text": "hi"}]},
            status=MessageStatus.COMPLETE,
        )
        db.add(prompt)
        db.flush()
        row = AgentMessage(
            session_id=self.session.id,
            role="assistant",
            parts={},
            status=MessageStatus.STREAMING,
            prompt_id=prompt.id,
        )
        db.add(row)
        db.flush()
        jobs.enqueue(db, "turn", row.id, group_key=f"session:{self.session.id}")
        db.commit()
        self.prompt_id = prompt.id
        self.id = row.id

    def row(self, db: Session) -> AgentMessage:
        db.expire_all()
        row = db.get(AgentMessage, self.id)
        assert row is not None
        return row

    def job_done(self, db: Session) -> bool:
        db.expire_all()
        return (
            db.query(Job).filter_by(kind="turn", ref_id=self.id).one().done_at
            is not None
        )


@pytest.fixture
def turn(engine_db: Session) -> _Turn:
    return _Turn(engine_db)


@pytest.fixture
def log() -> MemorySessionLog:
    return MemorySessionLog()


@pytest.fixture
def sink(turn: _Turn, log: MemorySessionLog) -> TurnSink:
    return TurnSink(log, turn.session.id, turn.id, parts=(), window=WINDOW)


async def _wire(log: MemorySessionLog, turn: _Turn) -> list[WireFrame]:
    frames = await session_frames(log, turn.session.id)
    return [WIRE_FRAME.validate_json(f.data) for f in frames]


async def _ids(log: MemorySessionLog, turn: _Turn) -> list[tuple[str, str]]:
    return [(f.id, f.event) for f in await session_frames(log, turn.session.id)]


async def _events(log: MemorySessionLog, turn: _Turn) -> list[str]:
    return [f.event for f in await session_frames(log, turn.session.id)]


def _stored(row: AgentMessage) -> list[Any]:
    return AgentMessageParts.model_validate(row.parts).parts


async def _settle_window(sink: TurnSink) -> None:
    """Wait until the sink's pump has flushed everything put so far."""
    await async_wait_for(
        lambda: True if sink._task is None or sink._task.done() else None,
        timeout=5,
        interval=WINDOW,
        message="the sink never flushed its queue",
    )


def test_place_is_the_identity_rule() -> None:
    parts = [_chart(), _ref(), TextPart(type="text", text="x")]

    assert place(parts, _chart(title="Again")) == 0
    assert place(parts, _ref("Renamed")) == 1
    assert place(parts, _chart(networks=("n2",))) == 3
    assert place(parts, TextPart(type="text", text="y")) == 3


async def test_deltas_merge_into_one_frame_and_one_text_part(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    for text in ("a", "b", "c"):
        sink.put(TextDelta(text))

    assert await sink.finish("complete") is True

    wire = await _wire(log, turn)
    assert wire[0] == TextDeltaFrame(message_id=turn.id, delta="abc")
    assert [f.event for f in wire] == ["text-delta", "message"]
    assert _stored(turn.row(engine_db)) == [TextPart(type="text", text="abc")]


async def test_a_delta_after_a_flush_gets_its_own_frame_but_joins_the_text_part(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(TextDelta("a"))
    await _settle_window(sink)
    sink.put(TextDelta("b"))

    await sink.finish("complete")

    assert await _events(log, turn) == ["text-delta", "text-delta", "message"]
    assert _stored(turn.row(engine_db)) == [TextPart(type="text", text="ab")]


async def test_a_part_after_text_starts_a_new_text_part(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(TextDelta("think"))
    sink.put(_call())
    sink.put(TextDelta("tail"))
    await _settle_window(sink)

    row = turn.row(engine_db)
    assert [p.type for p in _stored(row)] == ["text", "tool-call", "text"]
    assert row.status == MessageStatus.STREAMING
    wire = await _wire(log, turn)
    assert [f.event for f in wire] == ["text-delta", "part", "text-delta"]
    assert isinstance(wire[1], PartFrame)
    assert (wire[1].message_id, wire[1].index) == (turn.id, 1)
    await sink.aclose()


async def test_a_second_chart_with_the_same_definition_replaces_in_place(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(NewPart(_chart()))
    sink.put(_call())
    sink.put(NewPart(_chart(title="Again")))

    await sink.finish("complete")

    parts = _stored(turn.row(engine_db))
    assert [p.type for p in parts] == ["chart", "tool-call"]
    assert parts[0].title == "Again"
    indexes = [f.index for f in await _wire(log, turn) if isinstance(f, PartFrame)]
    assert indexes == [0, 1, 0]


async def test_a_second_report_ref_with_the_same_id_replaces_in_place(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(NewPart(_ref()))
    sink.put(NewPart(_ref("Renamed")))

    await sink.finish("complete")

    assert _stored(turn.row(engine_db)) == [_ref("Renamed")]
    indexes = [f.index for f in await _wire(log, turn) if isinstance(f, PartFrame)]
    assert indexes == [0, 0]


async def test_a_tool_call_appends_and_its_result_patches_the_summary_by_id(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(_call("c1"))
    sink.put(_call("c2"))
    sink.put(ToolResult(id="c1", summary="ok", touched=[]))

    await sink.finish("complete")

    parts = _stored(turn.row(engine_db))
    assert [(p.id, p.summary) for p in parts] == [("c1", "ok"), ("c2", "")]
    assert ToolResultFrame(
        message_id=turn.id, id="c1", summary="ok", touched=[]
    ) in await _wire(log, turn)


async def test_the_seed_parts_sit_before_the_turns_own(
    turn: _Turn, log: MemorySessionLog, engine_db: Session
) -> None:
    seed = [TextPart(type="text", text="seed")]
    row = turn.row(engine_db)
    row.parts = AgentMessageParts(parts=seed).model_dump(mode="json")
    engine_db.commit()
    sink = TurnSink(log, turn.session.id, turn.id, parts=seed, window=WINDOW)

    sink.put(_call())
    sink.put(TextDelta("x"))
    await sink.finish("complete")

    assert [p.type for p in _stored(turn.row(engine_db))] == [
        "text",
        "tool-call",
        "text",
    ]
    first = next(f for f in await _wire(log, turn) if isinstance(f, PartFrame))
    assert first.index == len(seed)


async def test_usage_history_and_delegations_land_on_the_row_not_the_log(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(TextDelta("answer"))
    sink.put(History([{"k": 1}]))
    await _metered_request(turn)
    sink.put(
        DelegationEnd(
            call_id="d1",
            agent="sub",
            parent_call_id="c1",
            input={"brief": "q"},
            output=None,
            status="succeeded",
            error=None,
            requests=2,
            input_tokens=1,
            output_tokens=1,
            cache_read_tokens=0,
            cache_write_tokens=0,
            started_at=utcnow(),
        )
    )

    await sink.finish("complete")

    row = turn.row(engine_db)
    assert row.status == MessageStatus.COMPLETE
    assert row.completed_at is not None
    assert row.model_messages == [{"k": 1}]
    assert (row.input_tokens, row.output_tokens) == (3, 4)
    runs = engine_db.scalars(
        select(AgentRun).where(AgentRun.message_id == turn.id)
    ).all()
    assert [(r.call_id, r.agent, r.parent_call_id, r.requests) for r in runs] == [
        ("d1", "sub", "c1", 2)
    ]
    wire = await _wire(log, turn)
    assert [f.event for f in wire] == ["text-delta", "message"]
    assert isinstance(wire[-1], MessageFrame)
    assert (wire[-1].message.input_tokens, wire[-1].message.output_tokens) == (3, 4)


async def test_a_delegation_with_a_review_stores_it_on_the_study_with_the_run_row(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    study = study_for(engine_db, turn.session)
    sink.put(
        DelegationEnd(
            call_id="d1",
            agent="bundle_reviewer",
            parent_call_id="c1",
            input={"brief": "q"},
            output={"outcome": "reviewed"},
            status="succeeded",
            error=None,
            requests=1,
            input_tokens=1,
            output_tokens=1,
            cache_read_tokens=0,
            cache_write_tokens=0,
            started_at=utcnow(),
            study_review=StudyReviewWrite(
                study_id=study.id,
                bundle_hash="h1",
                review={"outcome": "reviewed", "findings": []},
            ),
        )
    )

    await sink.finish("complete")

    engine_db.expire_all()
    stored = engine_db.get(Study, study.id)
    assert stored is not None
    assert stored.review == {"outcome": "reviewed", "findings": []}
    assert stored.review_bundle_hash == "h1"
    assert engine_db.scalars(
        select(AgentRun).where(AgentRun.message_id == turn.id)
    ).all()


async def test_the_last_failure_lands_on_the_row_and_in_the_settled_frame(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(Failed(MessageFailure(kind="provider", message="first", status=502)))
    sink.put(Failed(MessageFailure(kind="budget", message="spent", status=None)))

    await sink.finish("error")

    row = turn.row(engine_db)
    assert row.status == MessageStatus.ERROR
    assert row.failure == {"kind": "budget", "message": "spent", "status": None}
    wire = await _wire(log, turn)
    assert [f.event for f in wire] == ["message"]
    assert isinstance(wire[0], MessageFrame)
    assert wire[0].message.failure == MessageFailure(kind="budget", message="spent")
    assert wire[0].message.status == MessageStatus.ERROR


async def test_finish_settles_the_row_and_its_job_in_one_commit(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(TextDelta("x"))
    seen: list[tuple[MessageStatus, bool]] = []
    real_append = log.append

    async def _append(session_id: uuid.UUID, frames: Any) -> list[str]:
        if any(event == "message" for event, _ in frames):
            seen.append((turn.row(engine_db).status, turn.job_done(engine_db)))
        return await real_append(session_id, frames)

    log.append = _append  # type: ignore[method-assign]

    assert await sink.finish("complete") is True

    assert seen == [(MessageStatus.COMPLETE, True)]


@pytest.mark.parametrize(
    ("outcome", "status"),
    [
        ("complete", MessageStatus.COMPLETE),
        ("error", MessageStatus.ERROR),
        ("cancelled", MessageStatus.CANCELLED),
        ("interrupted", MessageStatus.INTERRUPTED),
    ],
)
async def test_finish_maps_the_outcome_to_the_terminal_status(
    turn: _Turn,
    sink: TurnSink,
    log: MemorySessionLog,
    engine_db: Session,
    outcome: Any,
    status: MessageStatus,
) -> None:
    sink.put(TextDelta("x"))

    await sink.finish(outcome)

    row = turn.row(engine_db)
    assert row.status == status
    assert _stored(row) == [TextPart(type="text", text="x")]
    assert turn.job_done(engine_db)
    last = (await _wire(log, turn))[-1]
    assert isinstance(last, MessageFrame)
    assert last.message.status == status
    assert last.message.completed_at is not None
    assert last.message.failure is None


@pytest.mark.parametrize(
    ("outcome", "recorded"),
    [("complete", ["study"]), ("error", [])],
    ids=["complete", "error"],
)
async def test_only_a_complete_turn_records_its_skill_load(
    turn: _Turn,
    sink: TurnSink,
    log: MemorySessionLog,
    engine_db: Session,
    outcome: Any,
    recorded: list[str],
) -> None:
    sink.put(
        NewPart(
            ToolCallPart(
                type="tool-call",
                id="l1",
                name=LOAD_TOOL_NAME,
                args={"skill": "study"},
            )
        )
    )
    sink.put(TextDelta("ok"))

    await sink.finish(outcome)

    engine_db.expire_all()
    session = engine_db.get(AgentSession, turn.session.id)
    assert session is not None
    assert session.skills == recorded
    sessions = [f for f in await _wire(log, turn) if isinstance(f, SessionFrame)]
    assert [f.skills for f in sessions] == [recorded] if recorded else sessions == []


async def test_the_settled_frame_is_last_and_carries_the_change_card(
    turn: _Turn,
    sink: TurnSink,
    log: MemorySessionLog,
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    card = ChangeCardPart(type="change-card", files=[], from_tree="a", to_tree="b")
    monkeypatch.setattr(turn_sink, "snapshot_turn", lambda *_a: card)
    sink.put(TextDelta("x"))

    await sink.finish("complete")

    assert _stored(turn.row(engine_db))[-1] == card
    wire = await _wire(log, turn)
    assert [f.event for f in wire] == ["text-delta", "message"]
    last = wire[-1]
    assert isinstance(last, MessageFrame)
    assert last.message.id == turn.id
    assert last.message.parts.parts == [TextPart(type="text", text="x"), card]
    assert last.message.rating is None
    assert last.message.parts_seq == (await _ids(log, turn))[0][0]


async def test_a_turn_end_requests_a_publish_with_its_message_id(
    turn: _Turn,
    sink: TurnSink,
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "pypsa_app.backend.services.projects.publish.bucket", lambda: object()
    )
    sink.put(TextDelta("x"))

    await sink.finish("complete")

    engine_db.expire_all()
    [request] = engine_db.scalars(select(StorePublishRequest)).all()
    assert (request.project_id, request.cause, request.message_id) == (
        turn.project.id,
        "turn",
        turn.id,
    )


async def test_a_title_proposal_writes_the_name_and_publishes_session_then_project(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    turn.project.name_is_default = True
    engine_db.commit()
    sink.put(TextDelta("x"))
    sink.put(TitleProposed("Peak load", "Grid study"))
    sink.put(_call())

    await sink.finish("complete")

    engine_db.expire_all()
    session = engine_db.get(AgentSession, turn.session.id)
    assert session is not None
    assert session.name == "Peak load"
    assert session.title_source == TitleSource.GENERATED
    wire = await _wire(log, turn)
    assert [f.event for f in wire] == [
        "text-delta",
        "part",
        "session",
        "project",
        "message",
    ]
    assert isinstance(wire[2], SessionFrame)
    assert wire[2].name == "Peak load"
    assert wire[3] == ProjectFrame(project_id=turn.project.id, name="Grid study")


async def test_a_title_refused_by_a_user_rename_publishes_nothing(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    session = engine_db.get(AgentSession, turn.session.id)
    assert session is not None
    session.title_source = TitleSource.USER
    engine_db.commit()
    sink.put(TextDelta("x"))
    sink.put(TitleProposed("Peak load", None))
    sink.put(_call())

    await sink.finish("complete")

    assert await _events(log, turn) == ["text-delta", "part", "message"]


async def test_monitors_changed_publishes_the_current_monitor_list(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    run = add_run(engine_db, project=turn.project)
    monitor = arm_run(engine_db, turn.session, run)
    engine_db.commit()
    sink.put(_call())
    sink.put(MonitorsChanged())
    await _settle_window(sink)

    wire = await _wire(log, turn)
    assert [f.event for f in wire] == ["part", "monitors"]
    assert isinstance(wire[1], MonitorsFrame)
    assert [m.id for m in wire[1].monitors] == [monitor.id]
    await sink.aclose()


async def test_a_compaction_sets_the_summary_and_publishes_a_compaction_part(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(TextDelta("answer"))
    sink.put(History([{"k": 1}]))
    sink.put(Compacted("the gist"))

    await sink.finish("complete")

    row = turn.row(engine_db)
    assert row.compact_summary == "the gist"
    marker = CompactionPart(type="compaction")
    assert _stored(row) == [TextPart(type="text", text="answer"), marker]
    assert PartFrame(message_id=turn.id, index=1, part=marker) in await _wire(log, turn)


async def test_parts_seq_is_the_id_of_the_last_live_frame_of_the_flush(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(_call())
    sink.put(TextDelta("x"))
    sink.put(TitleProposed("T", None))
    await _settle_window(sink)

    row = turn.row(engine_db)
    assert row.parts["version"] == 1
    assert [p["type"] for p in row.parts["parts"]] == ["tool-call", "text"]
    ids = await _ids(log, turn)
    assert [event for _, event in ids] == ["part", "text-delta", "session"]
    assert row.parts_seq == ids[1][0]

    sink.put(History([{"k": 1}]))
    await _settle_window(sink)

    assert turn.row(engine_db).parts_seq == ids[1][0]
    await sink.aclose()


async def test_a_settled_row_makes_the_next_flush_report_gone(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put(TextDelta("x"))
    await _settle_window(sink)
    assert not sink.gone.is_set()
    assert settle_message(engine_db, turn.id, MessageStatus.CANCELLED)
    engine_db.commit()
    assert not turn.job_done(engine_db)

    sink.put(_call())
    await _settle_window(sink)

    assert sink.gone.is_set()
    assert turn.job_done(engine_db)
    assert await sink.finish("complete") is False
    row = turn.row(engine_db)
    assert row.status == MessageStatus.CANCELLED
    assert [p.type for p in _stored(row)] == ["text"]


async def test_a_deleted_row_makes_finish_report_gone(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put(TextDelta("x"))
    engine_db.delete(turn.row(engine_db))
    engine_db.commit()

    assert await sink.finish("complete") is False
    assert sink.gone.is_set()
    assert turn.job_done(engine_db)


async def test_finish_on_a_row_settled_elsewhere_closes_the_job(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(TextDelta("x"))
    assert settle_message(engine_db, turn.id, MessageStatus.CANCELLED)
    engine_db.commit()
    assert not turn.job_done(engine_db)

    assert await sink.finish("complete") is False

    assert turn.row(engine_db).status == MessageStatus.CANCELLED
    assert turn.job_done(engine_db)
    assert await _events(log, turn) == ["text-delta"]


async def test_aclose_stops_flushing_without_settling(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put(_call())

    await sink.aclose()

    assert turn.row(engine_db).status == MessageStatus.STREAMING
    assert not turn.job_done(engine_db)


async def test_a_flush_folds_only_the_entries_it_took(
    turn: _Turn, engine_db: Session
) -> None:
    committed: list[tuple[str, list[str]]] = []

    class _PutsDuringAppend(MemorySessionLog):
        calls = 0

        async def append(self, session_id: uuid.UUID, frames: Any) -> list[str]:
            self.calls += 1
            if self.calls == 1:
                sink.put(TextDelta("late"))
            if self.calls == 2:
                row = turn.row(engine_db)
                committed.append((row.parts_seq, [p.type for p in _stored(row)]))
            return await super().append(session_id, frames)

    log = _PutsDuringAppend()
    sink = TurnSink(log, turn.session.id, turn.id, parts=(), window=WINDOW)
    sink.put(_call())
    sink.put(TitleProposed("T", None))
    await _settle_window(sink)

    ids = await _ids(log, turn)
    assert [event for _, event in ids] == ["part", "session", "text-delta"]
    assert committed == [(ids[0][0], ["tool-call"])]
    row = turn.row(engine_db)
    assert (row.parts_seq, [p.type for p in _stored(row)]) == (
        ids[2][0],
        ["tool-call", "text"],
    )
    await sink.aclose()


def test_interrupt_turn_keeps_the_parts_and_closes_the_job(
    turn: _Turn, engine_db: Session
) -> None:
    row = turn.row(engine_db)
    row.parts = {"version": 1, "parts": [{"type": "text", "text": "half"}]}
    engine_db.commit()

    assert interrupt_turn(engine_db, turn.id) is True
    engine_db.commit()

    row = turn.row(engine_db)
    assert row.status == MessageStatus.INTERRUPTED
    assert row.parts["parts"] == [{"type": "text", "text": "half"}]
    assert turn.job_done(engine_db)
    assert interrupt_turn(engine_db, turn.id) is False


async def test_announce_messages_publishes_each_row_to_its_own_session_and_skips_gone(
    turn: _Turn, log: MemorySessionLog, engine_db: Session
) -> None:
    other = _Turn(engine_db)

    await announce_messages(log, [turn.id, uuid.uuid4(), other.id])

    mine = await _wire(log, turn)
    theirs = await _wire(log, other)
    assert [f.event for f in mine] == ["message"]
    assert isinstance(mine[0], MessageFrame)
    assert mine[0].message.id == turn.id
    assert isinstance(theirs[0], MessageFrame)
    assert (len(theirs), theirs[0].message.id) == (1, other.id)


async def test_announce_turn_opened_orders_prompt_then_reply(
    turn: _Turn, log: MemorySessionLog
) -> None:
    await announce_turn_opened(log, turn.id)

    wire = await _wire(log, turn)
    rows = [f.message.id for f in wire if isinstance(f, MessageFrame)]
    assert rows == [turn.prompt_id, turn.id]
    assert [f.event for f in wire] == ["message", "message"]


async def test_announce_turn_opened_on_a_gone_reply_publishes_nothing(
    turn: _Turn, log: MemorySessionLog
) -> None:
    await announce_turn_opened(log, uuid.uuid4())

    assert await _events(log, turn) == []


async def test_finish_waits_out_a_write_lock_another_connection_holds(
    turn: _Turn,
    sink: TurnSink,
    engine_db: Session,
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    """The worker's claim holds the SQLite write lock while a turn settles.

    Server mode has a bucket, so the settle requests a publish, a read then a write.
    """
    if engine_db.get_bind().dialect.name != "sqlite":
        pytest.skip("SQLite's single write lock")
    settings_override(mode="server", data_dir=str(tmp_path))
    sink.put(TextDelta("x"))
    await _settle_window(sink)
    locking = threading.Event()

    def on_execute(*args: Any) -> None:
        if args[2] == "BEGIN IMMEDIATE":
            locking.set()

    event.listen(get_engine(), "before_cursor_execute", on_execute)
    request.addfinalizer(
        lambda: event.remove(get_engine(), "before_cursor_execute", on_execute)
    )
    holder = get_engine().raw_connection()
    try:
        holder.execute("BEGIN IMMEDIATE")
        finishing = asyncio.create_task(sink.finish("error"))
        await async_wait_for(
            lambda: locking.is_set() or None,
            timeout=10,
            message="finish never asked for the write lock",
        )
        assert not finishing.done()
        holder.commit()

        assert await finishing is True
    finally:
        holder.close()

    assert turn.row(engine_db).status == MessageStatus.ERROR
    assert turn.job_done(engine_db)
