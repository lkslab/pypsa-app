"""Title-staleness pilot: the cadence read and the drift-checked retitle."""

import asyncio
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session

import pypsa_app.backend.services.agent.retitle as retitle
import pypsa_app.backend.services.agent.turns as turns
from agent_contract.schemas import ModelConfig
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    TitleSource,
    utcnow,
)
from pypsa_app.backend.services.agent.client import TurnEvent
from pypsa_app.backend.services.agent.errors import DecisionError
from pypsa_app.backend.services.agent.retitle import (
    maybe_retitle,
    retitle_context,
)
from pypsa_app.backend.services.agent.session import apply_generated_title
from pypsa_app.backend.services.agent.turns import TurnBuffer, TurnRegistry
from tests.helpers.agent import make_turn_spec
from tests.test_agent_turns import _ready_model, seed_first_exchange_session


@pytest.fixture
def app(app_factory: Any) -> Any:
    return app_factory()


CHAT = ModelConfig(model="chat-m", base_url="http://x/v1", api_key="k")
JEV = ModelConfig(model="jev", base_url="http://j/v1", api_key="k", kind="decision")
ROLES = {"chat": CHAT, "decision": JEV}


def _text(text: str) -> dict[str, Any]:
    return {"version": 1, "parts": [{"type": "text", "text": text}]}


def _add_exchange(db: Session, session_id: uuid.UUID, n: int) -> None:
    db.add(AgentMessage(session_id=session_id, role="user", parts=_text(f"q{n}")))
    db.add(AgentMessage(session_id=session_id, role="assistant", parts=_text(f"a{n}")))
    db.commit()


def _titled_session(db: Session, answered: int) -> AgentSession:
    _, session, _ = seed_first_exchange_session(db)
    assert apply_generated_title(db, session.id, "Peak load") == "Peak load"
    db.refresh(session)
    # Push the stamp back so rows seeded below are strictly after it.
    session.title_set_at = utcnow() - timedelta(minutes=1)
    db.commit()
    for n in range(answered):
        _add_exchange(db, session.id, n)
    return session


@pytest.mark.parametrize(
    ("answered", "due"),
    [(0, False), (1, False), (2, False), (3, True), (4, False), (5, False), (6, True)],
)
def test_cadence(db: Session, answered: int, *, due: bool) -> None:
    session = _titled_session(db, answered)
    context = retitle_context(db, session.id)
    assert (context is not None) is due
    if due:
        assert context.state.startswith("Title: Peak load")
        assert f"q{answered - 1}" in context.state


def test_turns_before_the_title_do_not_count(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db)
    for n in range(3):
        _add_exchange(db, session.id, n)
    apply_generated_title(db, session.id, "Peak load")
    assert retitle_context(db, session.id) is None


def test_user_titled_session_has_no_context(db: Session) -> None:
    session = _titled_session(db, 3)
    session.title_source = TitleSource.USER
    db.commit()
    assert retitle_context(db, session.id) is None


def test_derived_and_missing_session_have_no_context(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db)
    assert retitle_context(db, session.id) is None
    assert retitle_context(db, uuid.uuid4()) is None


def test_state_is_trimmed_and_oldest_dropped(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _titled_session(db, 0)
    session.title_set_at = utcnow()
    db.commit()
    for n in range(3):
        db.add(
            AgentMessage(
                session_id=session.id, role="user", parts=_text(f"{n}" + "x" * 5000)
            )
        )
        db.add(AgentMessage(session_id=session.id, role="assistant", parts=_text("y")))
    db.commit()
    monkeypatch.setattr(retitle, "STATE_TOTAL_BUDGET", 3200)
    context = retitle_context(db, session.id)
    assert context is not None
    assert len(context.state) <= 3200
    assert "2xxx" in context.state
    assert "0xxx" not in context.state
    assert "x" * (retitle.STATE_MESSAGE_BUDGET + 1) not in context.state


def _patch_requests(
    monkeypatch: pytest.MonkeyPatch,
    p_yes: float | Exception,
    title: str = "New topic",
    on_decision: Any = None,
) -> dict[str, list[dict[str, Any]]]:
    calls: dict[str, list[dict[str, Any]]] = {"decision": [], "title": []}

    async def fake_decision(payload: dict[str, Any]) -> dict[str, Any]:
        calls["decision"].append(payload)
        if on_decision is not None:
            await on_decision()
        if isinstance(p_yes, Exception):
            raise p_yes
        return {
            "answers": {"drifted": {"type": "noul", "p_yes": p_yes, "confidence": 1.0}},
            "cost": 0.0,
        }

    async def fake_title(payload: dict[str, Any]) -> str:
        calls["title"].append(payload)
        return title

    monkeypatch.setattr(retitle, "request_decision", fake_decision)
    monkeypatch.setattr(retitle, "request_title", fake_title)
    return calls


async def _run(session: AgentSession, budget: float = 5.0) -> list[TurnEvent]:
    buffer = TurnBuffer()
    await maybe_retitle(session.id, session.project_id, ROLES, "a", buffer, budget)
    await buffer.close()
    return [e async for e in buffer.subscribe()]


async def test_decision_request_shape(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _titled_session(db, 3)
    calls = _patch_requests(monkeypatch, 0.1)
    await _run(session)
    (payload,) = calls["decision"]
    assert payload["model"]["kind"] == "decision"
    assert payload["fallback"]["model"] == "chat-m"
    assert payload["subject_id"] == str(session.id)
    assert list(payload["questions"]) == ["drifted"]
    assert payload["questions"]["drifted"]["type"] == "noul"
    assert calls["title"] == []


async def test_threshold_is_strict(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _titled_session(db, 3)
    calls = _patch_requests(monkeypatch, 0.9)
    assert await _run(session) == []
    assert calls["title"] == []

    calls = _patch_requests(monkeypatch, 0.91)
    events = await _run(session)
    assert [e.event for e in events] == ["title"]
    assert events[0].data["session_title"] == "New topic"
    assert calls["title"][0]["kind"] == "session"
    with new_session() as fresh:
        saved = fresh.get(AgentSession, session.id)
        assert saved.name == "New topic"
        assert saved.title_source == TitleSource.GENERATED


async def test_title_is_named_from_the_persisted_user_message(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _titled_session(db, 3)
    calls = _patch_requests(monkeypatch, 0.99)
    await _run(session)
    assert calls["title"][0]["user_text"] == "q2"


def test_window_without_a_user_message_is_never_due(db: Session) -> None:
    # A monitor-resume turn's prompt is an `event` row, which the window skips.
    session = _titled_session(db, 0)
    session.title_set_at = utcnow()
    db.commit()
    for n in range(3):
        db.add(
            AgentMessage(
                session_id=session.id, role="event", parts=_text(f"outcome {n}")
            )
        )
        db.add(
            AgentMessage(session_id=session.id, role="assistant", parts=_text(f"a{n}"))
        )
    db.commit()
    assert retitle_context(db, session.id) is None


async def test_timeout_drops_the_check_without_a_write_or_event(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    session = _titled_session(db, 3)

    async def hang() -> None:
        await asyncio.sleep(10)

    _patch_requests(monkeypatch, 0.99, on_decision=hang)
    with caplog.at_level("WARNING"):
        events = await _run(session, budget=0.05)
    assert events == []
    assert any(r.getMessage() == "Retitle timed out" for r in caplog.records)
    with new_session() as fresh:
        assert fresh.get(AgentSession, session.id).name == "Peak load"


async def test_not_due_makes_no_calls(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _titled_session(db, 2)
    calls = _patch_requests(monkeypatch, 0.99)
    assert await _run(session) == []
    assert calls == {"decision": [], "title": []}


async def test_rename_during_decision_wins_without_event(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _titled_session(db, 3)

    async def rename() -> None:
        with new_session() as other:
            row = other.get(AgentSession, session.id)
            row.name = "Mine"
            row.title_source = TitleSource.USER
            other.commit()

    _patch_requests(monkeypatch, 0.99, on_decision=rename)
    assert await _run(session) == []
    with new_session() as fresh:
        assert fresh.get(AgentSession, session.id).name == "Mine"


async def test_decision_error_is_swallowed_with_a_warning(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    session = _titled_session(db, 3)
    _patch_requests(monkeypatch, DecisionError("boom"))
    with caplog.at_level("WARNING"):
        events = await asyncio.wait_for(_run(session), 5)
    assert events == []
    assert any(
        r.levelname == "WARNING" and r.session_id == str(session.id)
        for r in caplog.records
    )
    with new_session() as fresh:
        assert fresh.get(AgentSession, session.id).name == "Peak load"


async def test_turn_dispatches_a_generated_title_to_the_retitle_check(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, session, msg = seed_first_exchange_session(db)
    _ready_model(db, monkeypatch)
    apply_generated_title(db, session.id, "Peak load")
    session.title_set_at = utcnow() - timedelta(minutes=1)
    db.commit()
    for n in range(2):
        _add_exchange(db, session.id, n)

    async def fake_stream(payload: dict[str, Any]) -> Any:
        yield TurnEvent("text-delta", {"delta": "It is 80 GW."})
        yield TurnEvent("done", {})

    calls = _patch_requests(monkeypatch, DecisionError("down"))
    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )
    registry = TurnRegistry()
    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=user.id,
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    task = registry._tasks[msg.id]
    buffer = registry.get_buffer(msg.id)
    events = [e async for e in buffer.subscribe()]
    await asyncio.wait_for(task, 5)
    assert [e.event for e in events] == ["text-delta", "done"]
    assert len(calls["decision"]) == 1
