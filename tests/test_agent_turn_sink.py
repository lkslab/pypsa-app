"""`TurnSink` numbering, the typed log, the part fold and the terminal writes."""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from pypsa_app.backend import jobs
from pypsa_app.backend.models import (
    AgentMessage,
    AgentRun,
    AgentSession,
    Job,
    MessageStatus,
    Project,
    TitleSource,
    utcnow,
)
from pypsa_app.backend.schemas.agent import (
    LOAD_TOOL_NAME,
    AgentMessageParts,
    ChangeCardPart,
    ChartPart,
    CompactionPart,
    ReportRefPart,
    SkillPart,
    TextPart,
    ToolCallPart,
)
from pypsa_app.backend.schemas.turn_events import (
    WIRE_EVENT,
    BoardEvent,
    DoneEvent,
    FailureEvent,
    PartEvent,
    SnapshotEvent,
    TextDeltaEvent,
    TitleEvent,
    ToolResultEvent,
    UsageEvent,
    WireEvent,
)
from pypsa_app.backend.services.agent import turn_sink
from pypsa_app.backend.services.agent.status import settle_message
from pypsa_app.backend.services.agent.turn_log import MemoryTurnLog
from pypsa_app.backend.services.agent.turn_sink import (
    Compacted,
    DelegationEnd,
    History,
    NewPart,
    TitleProposed,
    ToolReturn,
    TurnSink,
    fail_turn,
    interrupt_turn,
    place,
)
from tests.helpers.agent_monitors import add_session
from tests.helpers.users import add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

WINDOW = 0.01
CHART_ID = "11111111-1111-1111-1111-111111111111"
REPORT_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


def _call(call_id: str = "c1", **fields: Any) -> NewPart:
    return NewPart(
        ToolCallPart(type="tool-call", id=call_id, name="t", args={}, **fields)
    )


def _chart(directive: str = "::chart{a}", title: str = "Capacity") -> ChartPart:
    return ChartPart.model_validate(
        {
            "type": "chart",
            "project_id": CHART_ID,
            "definition": {
                "source": "statistics",
                "form": "bar",
                "query": {},
                "networks": ["n1"],
            },
            "title": title,
            "directive": directive,
        }
    )


def _ref(name: str = "Report") -> ReportRefPart:
    return ReportRefPart(type="report-ref", report_id=REPORT_ID, name=name)


def _usage(**fields: int) -> UsageEvent:
    return UsageEvent(
        **{
            "input_tokens": 3,
            "output_tokens": 4,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
        }
        | fields
    )


class _Turn:
    """A streaming assistant row with its open job."""

    def __init__(self, db: Session) -> None:
        self.user = add_user(db)
        self.project: Project = add_project(db, self.user)
        self.session: AgentSession = add_session(db, self.user, self.project)
        row = AgentMessage(
            session_id=self.session.id,
            role="assistant",
            parts={},
            status=MessageStatus.STREAMING,
        )
        db.add(row)
        db.flush()
        jobs.enqueue(db, "turn", row.id, group_key=f"session:{self.session.id}")
        db.commit()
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
def log() -> MemoryTurnLog:
    return MemoryTurnLog()


@pytest.fixture
def sink(turn: _Turn, log: MemoryTurnLog) -> TurnSink:
    return TurnSink(log, turn.id, parts=(), window=WINDOW)


async def _wire(log: MemoryTurnLog, turn: _Turn) -> list[tuple[int, WireEvent]]:
    frames = await log.read_after(turn.id, 0)
    return [(f.seq, WIRE_EVENT.validate_json(f.data)) for f in frames]


async def _events(log: MemoryTurnLog, turn: _Turn) -> list[tuple[int, str]]:
    return [(f.seq, f.event) for f in await log.read_after(turn.id, 0)]


def _stored(row: AgentMessage) -> list[Any]:
    return AgentMessageParts.model_validate(row.parts).parts


async def _settle_window() -> None:
    await asyncio.sleep(WINDOW * 10)


def test_place_is_the_identity_rule() -> None:
    parts = [_call().part, _chart("::chart{a}"), _ref()]

    assert place(parts, _chart("::chart{a}", title="Again")) == 1
    assert place(parts, _chart("::chart{b}")) == 3
    assert place(parts, _ref("Renamed")) == 2
    assert place(parts, _call().part) == 3
    assert place([], _ref()) == 0


async def test_deltas_merge_into_one_numbered_event_and_one_text_part(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    for text in ("a", "b", "c"):
        sink.put(TextDeltaEvent(delta=text))

    assert await sink.finish("complete") is True

    assert await _wire(log, turn) == [
        (1, TextDeltaEvent(delta="abc")),
        (3, DoneEvent(outcome="complete")),
    ]
    assert _stored(turn.row(engine_db)) == [TextPart(type="text", text="abc")]


async def test_a_delta_after_a_flush_gets_its_own_seq_but_joins_the_text_part(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    sink.put(TextDeltaEvent(delta="a"))
    await _settle_window()
    sink.put(TextDeltaEvent(delta="b"))

    await sink.finish("complete")

    assert await _events(log, turn) == [
        (1, "text-delta"),
        (2, "text-delta"),
        (4, "done"),
    ]
    assert _stored(turn.row(engine_db)) == [TextPart(type="text", text="ab")]


async def test_a_part_event_after_text_starts_a_new_text_part(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    sink.put(TextDeltaEvent(delta="think"))
    sink.put(_call())
    sink.put(TextDeltaEvent(delta="tail"))
    await _settle_window()

    row = turn.row(engine_db)
    assert [p.type for p in _stored(row)] == ["text", "tool-call", "text"]
    assert row.parts_seq == 3
    assert row.status == MessageStatus.STREAMING
    wire = await _wire(log, turn)
    assert [e.event for _, e in wire] == ["text-delta", "part", "text-delta"]
    assert isinstance(wire[1][1], PartEvent)
    assert wire[1][1].index == 1


async def test_a_second_chart_with_the_same_directive_replaces_in_place(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    sink.put(NewPart(_chart()))
    sink.put(_call())
    sink.put(NewPart(_chart(title="Again")))

    await sink.finish("complete")

    parts = _stored(turn.row(engine_db))
    assert [p.type for p in parts] == ["chart", "tool-call"]
    assert parts[0].title == "Again"
    indexes = [e.index for _, e in await _wire(log, turn) if isinstance(e, PartEvent)]
    assert indexes == [0, 1, 0]


async def test_a_second_report_ref_with_the_same_id_replaces_in_place(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    sink.put(NewPart(_ref()))
    sink.put(NewPart(_ref("Renamed")))

    await sink.finish("complete")

    assert _stored(turn.row(engine_db)) == [_ref("Renamed")]
    indexes = [e.index for _, e in await _wire(log, turn) if isinstance(e, PartEvent)]
    assert indexes == [0, 0]


async def test_a_tool_call_appends_and_its_result_patches_the_summary_by_id(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    sink.put(_call("c1"))
    sink.put(_call("c2"))
    sink.put(ToolResultEvent(id="c1", summary="ok", touched=[]))

    await sink.finish("complete")

    parts = _stored(turn.row(engine_db))
    assert [(p.id, p.summary) for p in parts] == [("c1", "ok"), ("c2", "")]
    assert (3, ToolResultEvent(id="c1", summary="ok", touched=[])) in await _wire(
        log, turn
    )


async def test_the_seed_parts_sit_before_the_turns_own(
    turn: _Turn, log: MemoryTurnLog, engine_db: Session
) -> None:
    seed = [SkillPart(type="skill", name="study")]
    row = turn.row(engine_db)
    row.parts = AgentMessageParts(parts=seed).model_dump(mode="json")
    engine_db.commit()
    sink = TurnSink(log, turn.id, parts=seed, window=WINDOW)

    sink.put(_call())
    sink.put(TextDeltaEvent(delta="x"))
    await sink.finish("complete")

    assert [p.type for p in _stored(turn.row(engine_db))] == [
        "skill",
        "tool-call",
        "text",
    ]
    first = next(e for _, e in await _wire(log, turn) if isinstance(e, PartEvent))
    assert first.index == len(seed)


async def test_usage_history_and_delegations_land_on_the_row_not_the_log(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    sink.put(TextDeltaEvent(delta="answer"))
    sink.put(History([{"k": 1}]))
    sink.put(_usage())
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
    # History and the delegation are signals: they keep their seqs, never reach the log.
    assert await _events(log, turn) == [
        (1, "text-delta"),
        (3, "usage"),
        (6, "done"),
    ]


async def test_a_board_event_passes_through_to_the_log_and_leaves_the_row(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    board = BoardEvent(
        project_id=uuid.uuid4(),
        scope_kind="planned",
        scope_id="s1",
        entry_ids=[uuid.uuid4()],
    )
    sink.put(TextDeltaEvent(delta="answer"))
    sink.put(board)

    await sink.finish("complete")

    assert await _events(log, turn) == [(1, "text-delta"), (2, "board"), (4, "done")]
    (_seq, wired) = (await _wire(log, turn))[1]
    assert wired == board
    row = turn.row(engine_db)
    assert [getattr(p, "text", None) for p in _stored(row)] == ["answer"]


async def test_a_failure_is_logged(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog
) -> None:
    failure = FailureEvent(kind="budget", message="spent", status=None)
    sink.put(failure)

    await sink.finish("error")

    assert await _wire(log, turn) == [(1, failure), (3, DoneEvent(outcome="error"))]


@pytest.mark.parametrize(
    "event",
    [
        SnapshotEvent(parts=[]),
        TitleEvent(session_title=None, project_name=None, project_id=uuid.uuid4()),
        DoneEvent(outcome="complete"),
        PartEvent(index=0, part=TextPart(type="text", text="x")),
    ],
    ids=["snapshot", "title", "done", "part"],
)
async def test_sink_written_events_cannot_be_put(
    sink: TurnSink, event: WireEvent
) -> None:
    with pytest.raises(ValueError, match="written by the sink"):
        sink.put(event)


async def test_finish_settles_the_row_and_its_job_in_one_commit(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    sink.put(TextDeltaEvent(delta="x"))
    seen: list[tuple[MessageStatus, bool]] = []
    real_append = log.append

    async def _append(turn_id: uuid.UUID, entries: Any) -> None:
        if any(isinstance(e.event, DoneEvent) for e in entries):
            seen.append((turn.row(engine_db).status, turn.job_done(engine_db)))
        await real_append(turn_id, entries)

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
    log: MemoryTurnLog,
    engine_db: Session,
    outcome: Any,
    status: MessageStatus,
) -> None:
    sink.put(TextDeltaEvent(delta="x"))

    await sink.finish(outcome)

    row = turn.row(engine_db)
    assert row.status == status
    assert _stored(row) == [TextPart(type="text", text="x")]
    assert turn.job_done(engine_db)
    assert (await _wire(log, turn))[-1] == (3, DoneEvent(outcome=outcome))


@pytest.mark.parametrize(
    ("outcome", "recorded"),
    [("complete", ["study"]), ("error", [])],
    ids=["complete", "error"],
)
async def test_only_a_complete_turn_records_its_skill_load(
    turn: _Turn, sink: TurnSink, engine_db: Session, outcome: Any, recorded: list[str]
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
    sink.put(TextDeltaEvent(delta="ok"))

    await sink.finish(outcome)

    engine_db.expire_all()
    session = engine_db.get(AgentSession, turn.session.id)
    assert session is not None
    assert session.skills == recorded


async def test_finish_carries_a_change_card_then_done_in_the_one_commit(
    turn: _Turn,
    sink: TurnSink,
    log: MemoryTurnLog,
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    card = ChangeCardPart(type="change-card", files=[], from_tree="a", to_tree="b")
    monkeypatch.setattr(turn_sink, "snapshot_turn", lambda *_a: card)
    sink.put(TextDeltaEvent(delta="x"))

    await sink.finish("complete")

    assert _stored(turn.row(engine_db))[-1] == card
    assert (await _wire(log, turn))[-2:] == [
        (2, PartEvent(index=1, part=card)),
        (3, DoneEvent(outcome="complete")),
    ]


async def test_a_title_proposal_writes_the_session_title_and_logs_it_at_its_seq(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    sink.put(TextDeltaEvent(delta="x"))
    sink.put(TitleProposed("Peak load", None))

    await sink.finish("complete")

    engine_db.expire_all()
    session = engine_db.get(AgentSession, turn.session.id)
    assert session is not None
    assert session.name == "Peak load"
    assert session.title_source == TitleSource.GENERATED
    assert (
        2,
        TitleEvent(
            session_title="Peak load", project_name=None, project_id=turn.project.id
        ),
    ) in await _wire(log, turn)


async def test_a_title_refused_by_a_user_rename_logs_nothing(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    session = engine_db.get(AgentSession, turn.session.id)
    assert session is not None
    session.title_source = TitleSource.USER
    engine_db.commit()
    sink.put(TextDeltaEvent(delta="x"))
    sink.put(TitleProposed("Peak load", None))
    sink.put(_call())

    await sink.finish("complete")

    assert [name for _, name in await _events(log, turn)] == [
        "text-delta",
        "part",
        "done",
    ]


async def test_wire_events_after_a_title_follow_it_in_seq_order(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog
) -> None:
    sink.put(TextDeltaEvent(delta="x"))
    sink.put(TitleProposed("Peak load", None))
    sink.put(_call())

    await sink.finish("complete")

    assert await _events(log, turn) == [
        (1, "text-delta"),
        (2, "title"),
        (3, "part"),
        (5, "done"),
    ]


async def test_a_compaction_sets_the_summary_and_logs_a_compaction_part(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    sink.put(TextDeltaEvent(delta="answer"))
    sink.put(History([{"k": 1}]))
    sink.put(Compacted("the gist"))

    await sink.finish("complete")

    row = turn.row(engine_db)
    assert row.compact_summary == "the gist"
    marker = CompactionPart(type="compaction")
    assert _stored(row) == [TextPart(type="text", text="answer"), marker]
    assert (3, PartEvent(index=1, part=marker)) in await _wire(log, turn)


async def test_a_settled_row_makes_the_next_flush_report_gone(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put(TextDeltaEvent(delta="x"))
    await _settle_window()
    assert not sink.gone.is_set()
    assert settle_message(engine_db, turn.id, MessageStatus.CANCELLED)
    engine_db.commit()
    assert not turn.job_done(engine_db)

    sink.put(_call())
    await _settle_window()

    assert sink.gone.is_set()
    assert turn.job_done(engine_db)
    assert await sink.finish("complete") is False
    row = turn.row(engine_db)
    assert row.status == MessageStatus.CANCELLED
    assert [p.type for p in _stored(row)] == ["text"]


async def test_a_deleted_row_makes_finish_report_gone(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put(TextDeltaEvent(delta="x"))
    engine_db.delete(turn.row(engine_db))
    engine_db.commit()

    assert await sink.finish("complete") is False
    assert sink.gone.is_set()
    assert turn.job_done(engine_db)


async def test_finish_on_a_row_settled_elsewhere_closes_the_job(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put(TextDeltaEvent(delta="x"))
    assert settle_message(engine_db, turn.id, MessageStatus.CANCELLED)
    engine_db.commit()
    assert not turn.job_done(engine_db)

    assert await sink.finish("complete") is False

    assert turn.row(engine_db).status == MessageStatus.CANCELLED
    assert turn.job_done(engine_db)


async def test_aclose_stops_flushing_without_settling(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put(_call())

    await sink.aclose()

    assert turn.row(engine_db).status == MessageStatus.STREAMING
    assert not turn.job_done(engine_db)


async def test_fail_turn_settles_error_closes_the_job_and_logs_failure_then_done(
    turn: _Turn, log: MemoryTurnLog, engine_db: Session
) -> None:
    failure = FailureEvent(kind="refused", message="no agent")

    await fail_turn(log, turn.id, failure)

    assert turn.row(engine_db).status == MessageStatus.ERROR
    assert turn.job_done(engine_db)
    assert await _wire(log, turn) == [(1, failure), (2, DoneEvent(outcome="error"))]


async def test_fail_turn_leaves_a_settled_row_alone(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    sink.put(TextDeltaEvent(delta="x"))
    await sink.finish("complete")
    logged = await _events(log, turn)

    await fail_turn(log, turn.id, FailureEvent(kind="refused", message="late"))

    assert turn.row(engine_db).status == MessageStatus.COMPLETE
    assert await _events(log, turn) == logged


async def test_fail_turn_closes_the_job_of_a_settled_row(
    turn: _Turn, engine_db: Session, log: MemoryTurnLog
) -> None:
    assert settle_message(engine_db, turn.id, MessageStatus.COMPLETE)
    engine_db.commit()
    assert not turn.job_done(engine_db)

    await fail_turn(log, turn.id, FailureEvent(kind="refused", message="late"))

    assert turn.row(engine_db).status == MessageStatus.COMPLETE
    assert turn.job_done(engine_db)


async def test_fail_turn_logs_for_a_row_a_refusing_claim_already_settled(
    turn: _Turn, engine_db: Session, log: MemoryTurnLog
) -> None:
    assert settle_message(engine_db, turn.id, MessageStatus.ERROR)
    jobs.mark_done(engine_db, "turn", turn.id)
    engine_db.commit()
    failure = FailureEvent(kind="refused", message="Project not found")

    await fail_turn(log, turn.id, failure)

    assert turn.row(engine_db).status == MessageStatus.ERROR
    assert await _wire(log, turn) == [(1, failure), (2, DoneEvent(outcome="error"))]


async def test_fail_turn_closes_the_job_of_a_gone_row(
    turn: _Turn, engine_db: Session, log: MemoryTurnLog
) -> None:
    engine_db.delete(turn.row(engine_db))
    engine_db.commit()

    await fail_turn(log, turn.id, FailureEvent(kind="refused", message="late"))

    assert turn.job_done(engine_db)


async def test_announce_cancelled_logs_only_done_cancelled(
    turn: _Turn, log: MemoryTurnLog
) -> None:
    await turn_sink.announce_cancelled(log, [turn.id])

    assert await _wire(log, turn) == [(1, DoneEvent(outcome="cancelled"))]


async def test_a_flush_folds_only_the_entries_it_took(
    turn: _Turn, engine_db: Session
) -> None:
    committed: list[tuple[int, list[str]]] = []

    class _PutsDuringAppend(MemoryTurnLog):
        calls = 0

        async def append(self, turn_id: uuid.UUID, entries: Any) -> None:
            self.calls += 1
            if self.calls == 1:
                sink.put(TextDeltaEvent(delta="late"))
            if self.calls == 2:
                row = turn.row(engine_db)
                committed.append((row.parts_seq, [p.type for p in _stored(row)]))
            await super().append(turn_id, entries)

    log = _PutsDuringAppend()
    sink = TurnSink(log, turn.id, parts=(), window=WINDOW)
    sink.put(_call())
    sink.put(TitleProposed("T", None))
    await _settle_window()

    assert committed == [(2, ["tool-call"])]
    row = turn.row(engine_db)
    assert (row.parts_seq, [p.type for p in _stored(row)]) == (3, ["tool-call", "text"])
    await sink.aclose()


async def test_the_whole_list_is_persisted_with_the_version_and_batch_seq(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put(_call())
    sink.put(TextDeltaEvent(delta="x"))
    await _settle_window()

    row = turn.row(engine_db)
    assert row.parts["version"] == 1
    assert [p["type"] for p in row.parts["parts"]] == ["tool-call", "text"]
    assert row.parts_seq == 2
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


async def test_a_nested_call_keeps_its_agent_and_parent_on_the_stored_part(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    """A nested agent's call stores its agent and parent; an outer call stays bare."""
    sink.put(_call("p1"))
    sink.put(_call("n1", agent="plotter", parent_id="p1"))
    sink.put(ToolResultEvent(id="n1", summary="# INDEX", touched=[]))

    await sink.finish("complete")

    outer, nested = _stored(turn.row(engine_db))
    assert (outer.agent, outer.parent_id) == (None, None)
    assert (nested.agent, nested.parent_id, nested.summary) == (
        "plotter",
        "p1",
        "# INDEX",
    )


async def test_a_tool_return_is_stored_on_its_part_and_never_logged(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    """Viewers tail the preview, the stored part keeps the whole return for
    the Context tab's call detail."""
    brief = {"topic": {"id": "capacity-expansion"}, "flags": ["a" * 300]}
    sink.put(_call("c1"))
    sink.put(_call("c2"))
    sink.put(ToolResultEvent(id="c1", summary="{", touched=[]))
    sink.put(ToolReturn(id="c1", result=brief))

    await sink.finish("complete")

    stored = turn.row(engine_db).parts["parts"]
    assert stored[0]["summary"] == "{"
    assert stored[0]["result"] == brief
    # A call with no return came back stores no result key at all.
    assert "result" not in stored[1]
    assert all(
        "capacity-expansion" not in f.data for f in await log.read_after(turn.id, 0)
    )
    # The message list's schema drops it again.
    assert _stored(turn.row(engine_db))[0] == ToolCallPart(
        type="tool-call", id="c1", name="t", args={}, summary="{"
    )


async def test_a_tool_return_survives_a_mid_turn_flush(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put(_call("c1"))
    sink.put(ToolReturn(id="c1", result="whole"))
    await _settle_window()
    sink.put(TextDeltaEvent(delta="after"))

    await sink.finish("complete")

    assert turn.row(engine_db).parts["parts"][0]["result"] == "whole"


async def test_a_failures_message_lands_in_the_parts_blob(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    """The one line the chat shows for a failed turn survives a reload."""
    sink.put(FailureEvent(kind="provider", message="first"))
    sink.put(FailureEvent(kind="provider", message="The provider returned 500"))

    await sink.finish("error")

    row = turn.row(engine_db)
    assert row.status == MessageStatus.ERROR
    assert row.parts["error"] == "The provider returned 500"
    assert AgentMessageParts.model_validate(row.parts).error == (
        "The provider returned 500"
    )


async def test_a_complete_turn_stores_no_error_line(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put(TextDeltaEvent(delta="fine"))

    await sink.finish("complete")

    assert "error" not in turn.row(engine_db).parts


async def test_fail_turn_stores_its_message_as_the_error_line(
    turn: _Turn, log: MemoryTurnLog, engine_db: Session
) -> None:
    await fail_turn(
        log, turn.id, FailureEvent(kind="refused", message="No agent is configured")
    )

    row = turn.row(engine_db)
    assert row.status == MessageStatus.ERROR
    assert row.parts["error"] == "No agent is configured"


def test_a_chart_ref_with_the_same_entry_replaces_in_place() -> None:
    from uuid import uuid4

    from pypsa_app.backend.schemas.agent import ChartRefPart

    project_id, entry = uuid4(), uuid4()

    def card(title: str, entry_id=entry) -> ChartRefPart:
        return ChartRefPart(
            type="chart-ref",
            project_id=project_id,
            scope_kind="network",
            scope_id="networks/a.record",
            entry_id=entry_id,
            title=title,
            gist="g",
        )

    parts = [_chart("::chart{a}"), card("First")]
    assert place(parts, card("Again")) == 1
    assert place(parts, card("Other", uuid4())) == 2
