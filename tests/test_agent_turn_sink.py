"""`TurnSink` and the shared event fold: numbering, the log, the row fold, and the
terminal writes that settle a turn together with its job."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from agent_contract.skills import LOAD_TOOL_NAME
from pypsa_app.backend import jobs
from pypsa_app.backend.claims import db_now
from pypsa_app.backend.models import (
    AgentMessage,
    AgentRun,
    AgentSession,
    Job,
    MessageStatus,
    Project,
    TitleSource,
)
from pypsa_app.backend.schemas.agent import AgentMessageParts
from pypsa_app.backend.services.agent import turn_sink
from pypsa_app.backend.services.agent.status import settle_message
from pypsa_app.backend.services.agent.turn_log import LogEntry, MemoryTurnLog
from pypsa_app.backend.services.agent.turn_sink import (
    TurnSink,
    fail_turn,
    fold_parts,
    interrupt_turn,
)
from tests.helpers.agent_monitors import add_session
from tests.helpers.users import add_project, add_user

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

WINDOW = 0.01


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
            heartbeat_at=db_now(-timedelta(seconds=20)),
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
    return TurnSink(log, turn.id, window=WINDOW)


async def _events(log: MemoryTurnLog, turn: _Turn) -> list[tuple[int, str]]:
    return [(e.seq, e.event) for e in await log.read_after(turn.id, 0)]


async def _settle_window() -> None:
    await asyncio.sleep(WINDOW * 10)


async def test_deltas_merge_into_one_numbered_event(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog
) -> None:
    for text in ("a", "b", "c"):
        sink.put("text-delta", {"delta": text})

    assert await sink.finish("complete") is True

    entries = await log.read_after(turn.id, 0)
    assert [(e.seq, e.event) for e in entries] == [(1, "text-delta"), (3, "done")]
    assert entries[0].data == {"delta": "abc"}


async def test_a_delta_after_a_flush_gets_its_own_seq(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog
) -> None:
    sink.put("text-delta", {"delta": "a"})
    await _settle_window()
    sink.put("text-delta", {"delta": "b"})

    await sink.finish("complete")

    assert await _events(log, turn) == [
        (1, "text-delta"),
        (2, "text-delta"),
        (4, "done"),
    ]


async def test_text_stays_out_of_parts_until_a_tool_call_boundary(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put("text-delta", {"delta": "think"})
    sink.put("tool-call", {"id": "c1", "name": "t", "args": {}})
    sink.put("text-delta", {"delta": "tail"})
    await _settle_window()

    row = turn.row(engine_db)
    assert [p["type"] for p in row.parts["parts"]] == ["text", "tool-call"]
    assert row.parts_seq == 2
    assert row.status == MessageStatus.STREAMING

    await sink.finish("complete")
    assert [p["type"] for p in turn.row(engine_db).parts["parts"]] == [
        "text",
        "tool-call",
        "text",
    ]


async def test_refs_chips_and_the_tool_result_fold_into_parts(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put("tool-call", {"id": "c1", "name": "t", "args": {"x": 1}})
    sink.put("tool-result", {"id": "c1", "summary": "ok"})
    sink.put("report-ref", {"report_id": "r1", "name": "Report", "extra": "dropped"})
    sink.put("report-ref", {"report_id": "r1", "name": "Renamed"})

    await sink.finish("complete")

    assert turn.row(engine_db).parts["parts"] == [
        {
            "type": "tool-call",
            "id": "c1",
            "name": "t",
            "args": {"x": 1},
            "summary": "ok",
        },
        {"type": "report-ref", "report_id": "r1", "name": "Renamed"},
    ]


async def test_history_usage_and_delegations_land_on_the_row(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put("text-delta", {"delta": "answer"})
    sink.put("history", {"messages": [{"k": 1}]})
    sink.put("usage", {"input_tokens": 3, "output_tokens": 4})
    sink.put(
        "delegation-end",
        {
            "id": "d1",
            "agent": "sub",
            "parent_id": "c1",
            "input": "q",
            "started_at": "2026-01-01T00:00:00+00:00",
            "status": "succeeded",
            "output": "a",
            "usage": {"requests": 2},
        },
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


async def test_unlogged_events_never_reach_the_log(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog
) -> None:
    sink.put("text-delta", {"delta": "x"})
    sink.put("history", {"messages": []})
    sink.put("delegation-start", {"id": "d1"})

    await sink.finish("complete")

    assert await _events(log, turn) == [(1, "text-delta"), (5, "done")]


async def test_finish_settles_the_row_and_its_job_in_one_commit(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    sink.put("text-delta", {"delta": "x"})
    seen: list[tuple[MessageStatus, bool]] = []
    real_append = log.append

    async def _append(turn_id: uuid.UUID, entries: Any) -> None:
        if any(e.event == "done" for e in entries):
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
    turn: _Turn, sink: TurnSink, engine_db: Session, outcome: Any, status: MessageStatus
) -> None:
    sink.put("text-delta", {"delta": "x"})

    await sink.finish(outcome)

    row = turn.row(engine_db)
    assert row.status == status
    assert row.parts["parts"] == [{"type": "text", "text": "x"}]
    assert turn.job_done(engine_db)


@pytest.mark.parametrize(
    ("outcome", "recorded"),
    [("complete", ["study"]), ("error", [])],
    ids=["complete", "error"],
)
async def test_only_a_complete_turn_records_its_skill_load(
    turn: _Turn, sink: TurnSink, engine_db: Session, outcome: Any, recorded: list[str]
) -> None:
    sink.put(
        "tool-call", {"id": "l1", "name": LOAD_TOOL_NAME, "args": {"skill": "study"}}
    )
    sink.put("text-delta", {"delta": "ok"})

    await sink.finish(outcome)

    engine_db.expire_all()
    session = engine_db.get(AgentSession, turn.session.id)
    assert session is not None
    assert session.skills == recorded


async def test_finish_carries_a_change_card_before_done(
    turn: _Turn,
    sink: TurnSink,
    log: MemoryTurnLog,
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    card = {"type": "change-card", "files": [], "from_tree": "a", "to_tree": "b"}
    monkeypatch.setattr(turn_sink, "snapshot_turn", lambda *_a: card)
    sink.put("text-delta", {"delta": "x"})

    await sink.finish("complete")

    assert turn.row(engine_db).parts["parts"][-1] == card
    assert (await _events(log, turn))[-2:] == [(2, "change-card"), (3, "done")]


async def test_a_title_event_writes_the_session_title(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    sink.put("text-delta", {"delta": "x"})
    sink.put("title", {"session_title": "Peak load", "project_name": None})

    await sink.finish("complete")

    engine_db.expire_all()
    session = engine_db.get(AgentSession, turn.session.id)
    assert session is not None
    assert session.name == "Peak load"
    assert session.title_source == TitleSource.GENERATED
    entries = {e.event: e for e in await log.read_after(turn.id, 0)}
    assert entries["title"].data == {
        "session_title": "Peak load",
        "project_name": None,
        "project_id": str(turn.project.id),
    }
    assert entries["title"].seq == 2


async def test_a_title_refused_by_a_user_rename_is_dropped_from_the_log(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    session = engine_db.get(AgentSession, turn.session.id)
    assert session is not None
    session.title_source = TitleSource.USER
    engine_db.commit()
    sink.put("text-delta", {"delta": "x"})
    sink.put("title", {"session_title": "Peak load", "project_name": None})
    sink.put("tool-call", {"id": "c1", "name": "t", "args": {}})

    await sink.finish("complete")

    assert [e for _, e in await _events(log, turn)] == [
        "text-delta",
        "tool-call",
        "done",
    ]


async def test_a_compaction_event_sets_the_summary_and_a_bare_marker_part(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    sink.put("text-delta", {"delta": "answer"})
    sink.put("history", {"messages": [{"k": 1}]})
    sink.put("compaction", {"summary": "the gist"})

    await sink.finish("complete")

    row = turn.row(engine_db)
    assert row.compact_summary == "the gist"
    assert row.parts["parts"] == [
        {"type": "text", "text": "answer"},
        {"type": "compaction"},
    ]
    assert (3, "compaction") in await _events(log, turn)
    AgentMessageParts.model_validate(row.parts)


async def test_a_settled_row_makes_the_next_flush_report_gone(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    sink.put("text-delta", {"delta": "x"})
    await _settle_window()
    assert not sink.gone.is_set()
    assert settle_message(engine_db, turn.id, MessageStatus.CANCELLED)
    engine_db.commit()
    assert not turn.job_done(engine_db)

    sink.put("tool-call", {"id": "c1", "name": "t", "args": {}})
    await _settle_window()

    assert sink.gone.is_set()
    assert turn.job_done(engine_db)
    assert await sink.finish("complete") is False
    row = turn.row(engine_db)
    assert row.status == MessageStatus.CANCELLED
    assert row.parts == {}


async def test_a_deleted_row_makes_finish_report_gone(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put("text-delta", {"delta": "x"})
    engine_db.delete(turn.row(engine_db))
    engine_db.commit()

    assert await sink.finish("complete") is False
    assert sink.gone.is_set()
    assert turn.job_done(engine_db)


async def test_finish_on_a_row_settled_elsewhere_closes_the_job(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put("text-delta", {"delta": "x"})
    assert settle_message(engine_db, turn.id, MessageStatus.CANCELLED)
    engine_db.commit()
    assert not turn.job_done(engine_db)

    assert await sink.finish("complete") is False

    assert turn.row(engine_db).status == MessageStatus.CANCELLED
    assert turn.job_done(engine_db)


async def test_aclose_stops_flushing_without_settling(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put("tool-call", {"id": "c1", "name": "t", "args": {}})

    await sink.aclose()

    assert turn.row(engine_db).status == MessageStatus.STREAMING
    assert not turn.job_done(engine_db)


async def test_fail_turn_settles_error_closes_the_job_and_logs_error_then_done(
    turn: _Turn, log: MemoryTurnLog, engine_db: Session
) -> None:
    await fail_turn(log, turn.id, "start", "no agent")

    assert turn.row(engine_db).status == MessageStatus.ERROR
    assert turn.job_done(engine_db)
    entries = await log.read_after(turn.id, 0)
    assert [(e.seq, e.event) for e in entries] == [(1, "error"), (2, "done")]
    assert entries[0].data == {"kind": "start", "message": "no agent"}


async def test_fail_turn_leaves_a_settled_row_alone(
    turn: _Turn, sink: TurnSink, log: MemoryTurnLog, engine_db: Session
) -> None:
    sink.put("text-delta", {"delta": "x"})
    await sink.finish("complete")
    logged = await _events(log, turn)

    await fail_turn(log, turn.id, "start", "late")

    assert turn.row(engine_db).status == MessageStatus.COMPLETE
    assert await _events(log, turn) == logged


async def test_fail_turn_closes_the_job_of_a_settled_row(
    turn: _Turn, engine_db: Session, log: MemoryTurnLog
) -> None:
    assert settle_message(engine_db, turn.id, MessageStatus.COMPLETE)
    engine_db.commit()
    assert not turn.job_done(engine_db)

    await fail_turn(log, turn.id, "start", "late")

    assert turn.row(engine_db).status == MessageStatus.COMPLETE
    assert turn.job_done(engine_db)


async def test_fail_turn_logs_for_a_row_a_refusing_claim_already_settled(
    turn: _Turn, engine_db: Session, log: MemoryTurnLog
) -> None:
    assert settle_message(engine_db, turn.id, MessageStatus.ERROR)
    jobs.mark_done(engine_db, "turn", turn.id)
    engine_db.commit()

    await fail_turn(log, turn.id, "refused", "Project not found")

    assert turn.row(engine_db).status == MessageStatus.ERROR
    entries = await log.read_after(turn.id, 0)
    assert [(e.seq, e.event) for e in entries] == [(1, "error"), (2, "done")]
    assert entries[0].data == {"kind": "refused", "message": "Project not found"}


async def test_fail_turn_closes_the_job_of_a_gone_row(
    turn: _Turn, engine_db: Session, log: MemoryTurnLog
) -> None:
    engine_db.delete(turn.row(engine_db))
    engine_db.commit()

    await fail_turn(log, turn.id, "start", "late")

    assert turn.job_done(engine_db)


async def test_a_flush_folds_only_the_entries_it_took(
    turn: _Turn, engine_db: Session
) -> None:
    class _PutsDuringAppend(MemoryTurnLog):
        seen = False

        async def append(self, turn_id: uuid.UUID, entries: Any) -> None:
            if not self.seen:
                self.seen = True
                sink.put("text-delta", {"delta": "late"})
            await super().append(turn_id, entries)

    log = _PutsDuringAppend()
    sink = TurnSink(log, turn.id, window=WINDOW)
    sink.put("tool-call", {"id": "c1", "name": "t", "args": {}})
    sink.put("title", {"session_title": "T", "project_name": None})
    await _settle_window()

    row = turn.row(engine_db)
    assert row.parts_seq == 2
    assert [p["type"] for p in row.parts["parts"]] == ["tool-call"]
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


# The pure fold.


def _fold(*events: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return fold_parts([], [LogEntry(i + 1, e, d) for i, (e, d) in enumerate(events)])


def test_fold_does_not_mutate_its_input() -> None:
    parts = [{"type": "text", "text": "a"}]

    out = fold_parts(parts, [LogEntry(1, "text-delta", {"delta": "b"})])

    assert parts == [{"type": "text", "text": "a"}]
    assert out == [{"type": "text", "text": "ab"}]


def test_fold_ignores_a_figure_event() -> None:
    data = {
        "figure_id": "abc123.png",
        "name": "Chart",
        "caption": "a caption",
        "media_type": "image/png",
    }

    out = _fold(("text-delta", {"delta": "before"}), ("figure", data))

    assert out == [{"type": "text", "text": "before"}]


def test_fold_chart_event_into_a_chart_part() -> None:
    definition = {
        "source": "statistics",
        "form": "bar",
        "query": {"metric": "optimal_capacity"},
        "networks": ["n1"],
    }
    data = {
        "project_id": "11111111-1111-1111-1111-111111111111",
        "definition": definition,
        "title": "Capacity",
        "directive": '::chart{source="statistics" networks=\'["n1"]\'}',
        "lint": {"x": "carrier"},
    }

    out = _fold(("chart", data), ("chart", {**data, "title": "Again"}))

    expected = {k: v for k, v in data.items() if k != "lint"}
    assert out == [{"type": "chart", **expected, "title": "Again"}]


def test_chart_part_validates_the_definition() -> None:
    from pypsa_app.backend.schemas.agent import ChartPart

    part = ChartPart.model_validate(
        {
            "type": "chart",
            "project_id": "11111111-1111-1111-1111-111111111111",
            "definition": {
                "source": "statistics",
                "form": "bar",
                "query": {},
                "networks": ["n1"],
            },
            "title": "t",
            "directive": "::chart{}",
        }
    )
    assert part.definition.source == "statistics"


def test_fold_merges_text_and_fills_tool_summaries_by_id() -> None:
    out = _fold(
        ("text-delta", {"delta": "a"}),
        ("text-delta", {"delta": "b"}),
        ("tool-call", {"id": "c1", "name": "t", "args": {"x": 1}, "agent": "sub"}),
        ("tool-result", {"id": "c1", "summary": "done"}),
        ("text-delta", {"delta": "c"}),
        ("change-card", {"files": [], "from_tree": "a", "to_tree": "b"}),
    )

    assert [p["type"] for p in out] == ["text", "tool-call", "text", "change-card"]
    assert out[0]["text"] == "ab"
    assert out[1] == {
        "type": "tool-call",
        "id": "c1",
        "name": "t",
        "args": {"x": 1},
        "summary": "done",
        "agent": "sub",
    }
