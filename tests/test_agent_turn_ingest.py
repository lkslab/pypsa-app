"""Push ingestion: the log, the heartbeat, the fold, and the final settle."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agent_contract.schemas import PushBatch, PushEvent
from agent_contract.skills import LOAD_TOOL_NAME
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.auth.credentials import mint_scoped_credential
from pypsa_app.backend.claims import db_now
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentRun,
    AgentSession,
    MessageStatus,
    Project,
    TitleSource,
)
from pypsa_app.backend.schemas.agent import AgentMessageParts
from pypsa_app.backend.services.agent import turn_ingest
from pypsa_app.backend.services.agent.errors import TurnGoneError
from pypsa_app.backend.services.agent.turn_ingest import (
    fail_turn,
    fold_parts,
    ingest_push,
)
from pypsa_app.backend.services.agent.turn_log import LogEntry, MemoryTurnLog
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent_monitors import add_session
from tests.helpers.users import add_project, add_user, bearer_identity

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

PUSH = f"{API_V1_PREFIX}/agent/turns/{{}}/push"


def _batch(*events: tuple[int, str, dict[str, Any]], final: Any = None) -> PushBatch:
    return PushBatch(
        events=[PushEvent(seq=s, event=e, data=d) for s, e, d in events], final=final
    )


def _delta(seq: int, text: str) -> tuple[int, str, dict[str, Any]]:
    return (seq, "text-delta", {"delta": text})


def _call(seq: int, call_id: str = "c1") -> tuple[int, str, dict[str, Any]]:
    return (seq, "tool-call", {"id": call_id, "name": "t", "args": {}})


class _Turn:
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
        db.commit()
        self.id = row.id

    def row(self) -> AgentMessage:
        with new_session() as db:
            row = db.get(AgentMessage, self.id)
            assert row is not None
            db.expunge(row)
            return row


@pytest.fixture
def turn(engine_db: Session) -> _Turn:
    return _Turn(engine_db)


@pytest.fixture
def log() -> MemoryTurnLog:
    return MemoryTurnLog()


async def _events(log: MemoryTurnLog, turn: _Turn) -> list[tuple[int, str]]:
    return [(e.seq, e.event) for e in await log.read_after(turn.id, 0)]


def _heartbeat_age(turn: _Turn, engine_db: Session) -> float:
    engine_db.expire_all()
    row = engine_db.get(AgentMessage, turn.id)
    now = engine_db.scalar(select(db_now()))
    return (now - row.heartbeat_at).total_seconds()


async def test_a_push_logs_events_and_bumps_heartbeat_and_ack(
    turn: _Turn, log: MemoryTurnLog, engine_db: Session
) -> None:
    ack = await ingest_push(log, turn.id, _batch(_delta(1, "a"), _delta(2, "b")))

    assert (ack.acked_seq, ack.cancel) == (2, False)
    assert await _events(log, turn) == [(1, "text-delta"), (2, "text-delta")]
    assert turn.row().acked_seq == 2
    assert _heartbeat_age(turn, engine_db) < 10


async def test_a_keepalive_bumps_the_heartbeat_only(
    turn: _Turn, log: MemoryTurnLog, engine_db: Session
) -> None:
    ack = await ingest_push(log, turn.id, _batch())

    assert (ack.acked_seq, ack.cancel) == (0, False)
    assert await _events(log, turn) == []
    assert _heartbeat_age(turn, engine_db) < 10


async def test_a_duplicate_batch_is_a_no_op_acking_the_same_seq(
    turn: _Turn, log: MemoryTurnLog
) -> None:
    batch = _batch(_delta(1, "a"), _call(2))
    first = await ingest_push(log, turn.id, batch)
    before = turn.row().parts

    again = await ingest_push(log, turn.id, batch)

    assert again == first
    assert await _events(log, turn) == [(1, "text-delta"), (2, "tool-call")]
    assert turn.row().parts == before


async def test_a_gapped_batch_acks_the_old_seq_and_appends_nothing(
    turn: _Turn, log: MemoryTurnLog
) -> None:
    await ingest_push(log, turn.id, _batch(_delta(1, "a")))

    ack = await ingest_push(log, turn.id, _batch(_delta(3, "c")))

    assert ack.acked_seq == 1
    assert await _events(log, turn) == [(1, "text-delta")]
    assert turn.row().acked_seq == 1


async def test_a_resend_overlapping_the_ack_keeps_only_the_new_events(
    turn: _Turn, log: MemoryTurnLog
) -> None:
    await ingest_push(log, turn.id, _batch(_delta(1, "a"), _delta(2, "b")))

    ack = await ingest_push(log, turn.id, _batch(_delta(2, "b"), _delta(3, "c")))

    assert ack.acked_seq == 3
    assert await _events(log, turn) == [(i, "text-delta") for i in (1, 2, 3)]


async def test_text_stays_out_of_parts_until_a_tool_call_boundary(
    turn: _Turn, log: MemoryTurnLog
) -> None:
    await ingest_push(log, turn.id, _batch(_delta(1, "he"), _delta(2, "llo")))
    assert turn.row().parts == {}
    assert turn.row().parts_seq == 0

    await ingest_push(log, turn.id, _batch(_call(3), _delta(4, "tail")))

    row = turn.row()
    assert [p["type"] for p in row.parts["parts"]] == ["text", "tool-call"]
    assert row.parts["parts"][0]["text"] == "hello"
    assert row.parts_seq == 3


async def test_history_and_usage_land_on_the_row(
    turn: _Turn, log: MemoryTurnLog
) -> None:
    await ingest_push(
        log,
        turn.id,
        _batch(
            (1, "history", {"messages": [{"k": 1}]}),
            (2, "usage", {"input_tokens": 3, "output_tokens": 4}),
        ),
    )

    row = turn.row()
    assert row.model_messages == [{"k": 1}]
    assert (row.input_tokens, row.output_tokens) == (3, 4)
    # history never enters the log.
    assert await _events(log, turn) == [(2, "usage")]


async def test_the_ack_carries_cancel_once_requested(
    turn: _Turn, log: MemoryTurnLog, engine_db: Session
) -> None:
    engine_db.get(AgentMessage, turn.id).cancel_requested = True
    engine_db.commit()

    ack = await ingest_push(log, turn.id, _batch(_delta(1, "a")))

    assert ack.cancel is True


def _final_batch(**kwargs: Any) -> PushBatch:
    return _batch(
        _delta(1, "think"),
        _call(2),
        (3, "tool-result", {"id": "c1", "summary": "ok"}),
        _delta(4, "answer"),
        (5, "history", {"messages": [{"k": 1}]}),
        (6, "usage", {"input_tokens": 3, "output_tokens": 4}),
        (
            7,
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
        ),
        final="complete",
        **kwargs,
    )


async def test_a_final_batch_settles_the_row_with_everything(
    turn: _Turn, log: MemoryTurnLog, engine_db: Session
) -> None:
    ack = await ingest_push(log, turn.id, _final_batch())

    assert (ack.acked_seq, ack.cancel) == (7, False)
    row = turn.row()
    assert row.status == MessageStatus.COMPLETE
    assert row.completed_at is not None
    assert [p["type"] for p in row.parts["parts"]] == ["text", "tool-call", "text"]
    assert row.parts["parts"][1]["summary"] == "ok"
    assert row.parts["parts"][2]["text"] == "answer"
    assert row.model_messages == [{"k": 1}]
    assert (row.input_tokens, row.output_tokens) == (3, 4)
    runs = engine_db.scalars(
        select(AgentRun).where(AgentRun.message_id == turn.id)
    ).all()
    assert [(r.call_id, r.agent, r.parent_call_id, r.requests) for r in runs] == [
        ("d1", "sub", "c1", 2)
    ]
    events = await _events(log, turn)
    assert events[-1] == (9, "done")


@pytest.mark.parametrize(
    ("final", "recorded"),
    [("complete", ["study"]), ("error", [])],
    ids=["complete", "error"],
)
async def test_only_a_complete_turn_records_its_skill_load(
    turn: _Turn,
    log: MemoryTurnLog,
    engine_db: Session,
    final: str,
    recorded: list[str],
) -> None:
    load = (
        1,
        "tool-call",
        {"id": "l1", "name": LOAD_TOOL_NAME, "args": {"skill": "study"}},
    )
    await ingest_push(log, turn.id, _batch(load, _delta(2, "ok"), final=final))

    engine_db.expire_all()
    session = engine_db.get(AgentSession, turn.session.id)
    assert session is not None
    assert session.skills == recorded


async def test_a_final_batch_carries_a_change_card_before_done(
    turn: _Turn, log: MemoryTurnLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    card = {"type": "change-card", "files": [], "from_tree": "a", "to_tree": "b"}
    monkeypatch.setattr(turn_ingest, "snapshot_turn", lambda *_a: card)

    await ingest_push(log, turn.id, _batch(_delta(1, "x"), final="complete"))

    assert turn.row().parts["parts"][-1] == card
    assert (await _events(log, turn))[-2:] == [(2, "change-card"), (3, "done")]


@pytest.mark.parametrize(
    ("final", "status"),
    [
        ("error", MessageStatus.ERROR),
        ("cancelled", MessageStatus.CANCELLED),
    ],
)
async def test_final_maps_to_the_terminal_status(
    turn: _Turn, log: MemoryTurnLog, final: str, status: MessageStatus
) -> None:
    await ingest_push(log, turn.id, _batch(_delta(1, "x"), final=final))

    assert turn.row().status == status


async def test_a_replayed_final_batch_acks_and_writes_nothing(
    turn: _Turn, log: MemoryTurnLog, engine_db: Session
) -> None:
    await ingest_push(log, turn.id, _final_batch())
    settled = turn.row()
    logged = await _events(log, turn)

    ack = await ingest_push(log, turn.id, _final_batch())

    assert ack.acked_seq == 7
    assert turn.row().parts == settled.parts
    assert await _events(log, turn) == logged
    assert (
        len(
            engine_db.scalars(
                select(AgentRun).where(AgentRun.message_id == turn.id)
            ).all()
        )
        == 1
    )


async def test_done_lands_after_the_row_is_settled(
    turn: _Turn, log: MemoryTurnLog
) -> None:
    seen: list[MessageStatus] = []
    real_append = log.append

    async def _append(turn_id: uuid.UUID, entries: Any) -> None:
        if any(e.event == "done" for e in entries):
            seen.append(turn.row().status)
        await real_append(turn_id, entries)

    log.append = _append  # type: ignore[method-assign]

    await ingest_push(log, turn.id, _batch(_delta(1, "x"), final="complete"))

    assert seen == [MessageStatus.COMPLETE]


async def test_a_title_event_writes_the_session_title(
    turn: _Turn, log: MemoryTurnLog, engine_db: Session
) -> None:
    await ingest_push(
        log,
        turn.id,
        _batch(
            _delta(1, "x"),
            (2, "title", {"session_title": "Peak load", "project_name": None}),
            final="complete",
        ),
    )

    engine_db.expire_all()
    session = engine_db.get(AgentSession, turn.session.id)
    assert session.name == "Peak load"
    assert session.title_source == TitleSource.GENERATED
    entries = {e.event: e for e in await log.read_after(turn.id, 0)}
    assert entries["title"].data == {
        "session_title": "Peak load",
        "project_name": None,
        "project_id": str(turn.project.id),
    }
    assert entries["title"].seq == 2


async def test_a_failed_post_commit_append_does_not_lose_the_title_tail(
    turn: _Turn, log: MemoryTurnLog
) -> None:
    real_append = log.append

    async def _append(turn_id: uuid.UUID, entries: Any) -> None:
        if any(e.event == "title" for e in entries):
            msg = "redis hiccup"
            raise ConnectionError(msg)
        await real_append(turn_id, entries)

    log.append = _append  # type: ignore[method-assign]

    with pytest.raises(ConnectionError):
        await ingest_push(
            log,
            turn.id,
            _batch(
                _delta(1, "a"),
                (2, "title", {"session_title": "Peak load", "project_name": None}),
                _delta(3, "tail"),
            ),
        )

    row = turn.row()
    assert row.parts["parts"] == [{"type": "text", "text": "atail"}]
    assert row.parts_seq == 3
    assert row.acked_seq == 3


async def test_a_title_refused_by_a_user_rename_is_dropped_from_the_log(
    turn: _Turn, log: MemoryTurnLog, engine_db: Session
) -> None:
    engine_db.get(AgentSession, turn.session.id).title_source = TitleSource.USER
    engine_db.commit()

    await ingest_push(
        log,
        turn.id,
        _batch(
            _delta(1, "x"),
            (2, "title", {"session_title": "Peak load", "project_name": None}),
            _delta(3, "y"),
        ),
    )

    assert [e for _, e in await _events(log, turn)] == ["text-delta", "text-delta"]
    assert turn.row().acked_seq == 3


async def test_a_push_to_a_settled_row_acks_with_cancel(
    turn: _Turn, log: MemoryTurnLog, engine_db: Session
) -> None:
    await ingest_push(log, turn.id, _batch(_delta(1, "x"), final="complete"))
    logged = await _events(log, turn)

    ack = await ingest_push(log, turn.id, _batch(_delta(2, "late"), _delta(3, "r")))

    assert (ack.acked_seq, ack.cancel) == (3, True)
    assert await _events(log, turn) == logged


async def test_a_deleted_row_raises_gone(
    log: MemoryTurnLog, engine_db: Session
) -> None:
    with pytest.raises(TurnGoneError):
        await ingest_push(log, uuid.uuid4(), _batch(_delta(1, "x")))


async def test_fail_turn_settles_error_and_logs_error_then_done(
    turn: _Turn, log: MemoryTurnLog
) -> None:
    await ingest_push(log, turn.id, _batch(_delta(1, "x")))

    await fail_turn(log, turn.id, "start", "no agent")

    assert turn.row().status == MessageStatus.ERROR
    entries = await log.read_after(turn.id, 1)
    assert [(e.seq, e.event) for e in entries] == [(2, "error"), (3, "done")]
    assert entries[0].data == {"kind": "start", "message": "no agent"}


async def test_fail_turn_leaves_a_settled_row_alone(
    turn: _Turn, log: MemoryTurnLog
) -> None:
    await ingest_push(log, turn.id, _batch(_delta(1, "x"), final="complete"))
    logged = await _events(log, turn)

    await fail_turn(log, turn.id, "start", "late")

    assert turn.row().status == MessageStatus.COMPLETE
    assert await _events(log, turn) == logged


async def test_a_compaction_event_sets_the_summary_and_a_bare_marker_part(
    turn: _Turn, log: MemoryTurnLog
) -> None:
    await ingest_push(
        log,
        turn.id,
        _batch(
            _delta(1, "answer"),
            (2, "history", {"messages": [{"k": 1}]}),
            (3, "compaction", {"summary": "the gist"}),
            final="complete",
        ),
    )

    row = turn.row()
    assert row.compact_summary == "the gist"
    assert row.parts["parts"] == [
        {"type": "text", "text": "answer"},
        {"type": "compaction"},
    ]
    assert (3, "compaction") in await _events(log, turn)
    AgentMessageParts.model_validate(row.parts)


async def test_a_resent_compaction_batch_does_not_double_the_part(
    turn: _Turn, log: MemoryTurnLog
) -> None:
    batch = _batch(_delta(1, "a"), (2, "compaction", {"summary": "s"}))

    await ingest_push(log, turn.id, batch)
    await ingest_push(log, turn.id, batch)

    row = turn.row()
    assert [p["type"] for p in row.parts["parts"]] == ["text", "compaction"]


# The pure fold.


def _fold(*events: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return fold_parts([], [LogEntry(i + 1, e, d) for i, (e, d) in enumerate(events)])


def test_fold_does_not_mutate_its_input() -> None:
    parts = [{"type": "text", "text": "a"}]

    out = fold_parts(parts, [LogEntry(1, "text-delta", {"delta": "b"})])

    assert parts == [{"type": "text", "text": "a"}]
    assert out == [{"type": "text", "text": "ab"}]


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


# The HTTP surface.


@pytest.fixture
def app(app_factory, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    app = app_factory(
        (agent_router, f"{API_V1_PREFIX}/agent"),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
    )
    app.state.turn_log = MemoryTurnLog()
    bearer_identity(app, monkeypatch)
    return app


def _post(client: TestClient, turn_id: uuid.UUID, token: str | None) -> Any:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post(
        PUSH.format(turn_id),
        json={"events": [{"seq": 1, "event": "text-delta", "data": {"delta": "x"}}]},
        headers=headers,
    )


def test_the_push_route_acks_with_the_turns_own_credential(
    app: FastAPI, db: Session
) -> None:
    client = TestClient(app)
    t = _Turn(db)
    token = mint_scoped_credential(t.user.id, t.project.id, t.id, kind="turn")

    response = _post(client, t.id, token)

    assert response.status_code == 200
    assert response.json() == {"acked_seq": 1, "cancel": False}


def test_a_credential_for_another_turn_is_refused(app: FastAPI, db: Session) -> None:
    client = TestClient(app)
    t = _Turn(db)
    token = mint_scoped_credential(t.user.id, t.project.id, uuid.uuid4(), kind="turn")

    assert _post(client, t.id, token).status_code == 403
    assert t.row().acked_seq == 0


def test_a_cookie_caller_is_refused(app: FastAPI, db: Session) -> None:
    client = TestClient(app)
    t = _Turn(db)

    assert _post(client, t.id, None).status_code == 403


def test_a_deleted_turn_answers_410(app: FastAPI, db: Session) -> None:
    client = TestClient(app)
    t = _Turn(db)
    token = mint_scoped_credential(t.user.id, t.project.id, t.id, kind="turn")
    db.delete(db.get(AgentMessage, t.id))
    db.commit()

    assert _post(client, t.id, token).status_code == 410


def test_a_non_contiguous_batch_is_rejected(app: FastAPI, db: Session) -> None:
    client = TestClient(app)
    t = _Turn(db)
    token = mint_scoped_credential(t.user.id, t.project.id, t.id, kind="turn")

    response = client.post(
        PUSH.format(t.id),
        json={
            "events": [
                {"seq": 1, "event": "text-delta", "data": {}},
                {"seq": 3, "event": "text-delta", "data": {}},
            ]
        },
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 422


def test_fold_keeps_nested_call_attribution() -> None:
    """A nested agent's call stores its agent and parent; an outer call stays bare."""
    out = _fold(
        ("tool-call", {"id": "p1", "name": "plot", "args": {}}),
        (
            "tool-call",
            {
                "id": "n1",
                "name": "list_cards",
                "args": {},
                "agent": "plotter",
                "parent_id": "p1",
            },
        ),
        (
            "tool-result",
            {
                "id": "n1",
                "name": "list_cards",
                "summary": "# INDEX",
                "agent": "plotter",
            },
        ),
    )
    assert out == [
        {"type": "tool-call", "id": "p1", "name": "plot", "args": {}, "summary": ""},
        {
            "type": "tool-call",
            "id": "n1",
            "name": "list_cards",
            "args": {},
            "summary": "# INDEX",
            "agent": "plotter",
            "parent_id": "p1",
        },
    ]


def test_fold_stores_the_whole_result_next_to_its_preview() -> None:
    """A tool result's `result` is kept on the part, for the call route."""
    brief = {"topic": {"id": "capacity-expansion"}, "flags": ["a" * 300]}
    out = _fold(
        ("tool-call", {"id": "c1", "name": "scope_question", "args": {}}),
        (
            "tool-result",
            {"id": "c1", "name": "scope_question", "summary": "{", "result": brief},
        ),
    )
    assert out[0]["summary"] == "{"
    assert out[0]["result"] == brief


def test_fold_leaves_result_absent_when_the_event_has_none() -> None:
    """An older event shape without `result` stores no result key at all."""
    out = _fold(
        ("tool-call", {"id": "c1", "name": "x", "args": {}}),
        ("tool-result", {"id": "c1", "name": "x", "summary": "ok"}),
    )
    assert "result" not in out[0]


def test_streamed_drops_a_tool_results_whole_return() -> None:
    """The log's viewers get the preview; every other event passes through."""
    stripped = turn_ingest._streamed(
        LogEntry(1, "tool-result", {"id": "c1", "summary": "ok", "result": {"big": 1}})
    )
    assert stripped.data == {"id": "c1", "summary": "ok"}
    text = LogEntry(2, "text-delta", {"delta": "hi"})
    assert turn_ingest._streamed(text) is text


async def test_a_pushed_tool_result_logs_the_preview_and_folds_the_result(
    turn: _Turn, log: MemoryTurnLog
) -> None:
    """One push: viewers tail the preview, the stored part keeps the return."""
    await ingest_push(
        log,
        turn.id,
        _batch(
            (1, "tool-call", {"id": "c1", "name": "x", "args": {}}),
            (
                2,
                "tool-result",
                {"id": "c1", "name": "x", "summary": "ok", "result": {"big": 1}},
            ),
            final="complete",
        ),
    )

    logged = await log.read_after(turn.id, 0)
    results = [e for e in logged if e.event == "tool-result"]
    assert results
    assert "result" not in results[0].data
    parts = turn.row().parts["parts"]
    assert parts[0]["result"] == {"big": 1}


async def test_an_error_events_message_lands_in_the_parts_blob(
    turn: _Turn, log: MemoryTurnLog
) -> None:
    """The one line the chat shows for a failed turn survives a reload."""
    await ingest_push(
        log,
        turn.id,
        _batch(
            (1, "error", {"kind": "provider", "message": "The provider returned 500"}),
            final="error",
        ),
    )

    row = turn.row()
    assert row.status == MessageStatus.ERROR
    assert row.parts["error"] == "The provider returned 500"


async def test_fail_turn_stores_its_message_as_the_error_line(
    turn: _Turn, log: MemoryTurnLog
) -> None:
    await fail_turn(log, turn.id, "service", "Agent service is unreachable")

    row = turn.row()
    assert row.status == MessageStatus.ERROR
    assert row.parts["error"] == "Agent service is unreachable"
