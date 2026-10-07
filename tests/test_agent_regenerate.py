"""Regenerating the last reply in place, and switching between its versions."""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.api.routes.feedback import router as feedback_router
from pypsa_app.backend.models import AgentMessage, AgentSession, Feedback
from pypsa_app.backend.services.agent import llm
from pypsa_app.backend.services.agent.errors import TurnInProgressError
from pypsa_app.backend.services.agent.history import build_history
from pypsa_app.backend.services.agent.turn_open import open_regenerate_turn
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent_llm import stub_models_fetch
from tests.test_agent_routes import _add_project, _caller, _create_session

pytestmark = pytest.mark.prefect

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


@pytest.fixture(autouse=True)
def _models(monkeypatch: pytest.MonkeyPatch):
    llm._discovery_cache.clear()
    stub_models_fetch(monkeypatch, {"data": [{"id": "default-model"}]})
    yield
    llm._discovery_cache.clear()


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        (feedback_router, API_V1_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        agent_llm_api_key="sk-test",
    )


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.fixture
def specs(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> list:
    """Every spec handed to the turn registry, in order; no turn runs."""
    captured: list = []
    monkeypatch.setattr(app.state.turns, "start", captured.append)
    return captured


def _seed(
    db: Session,
    session_id: str,
    role: str,
    text: str,
    *,
    prompt_id: uuid.UUID | None = None,
    active: bool = True,
    status: str = "complete",
    seconds: int = 0,
) -> AgentMessage:
    message = AgentMessage(
        session_id=uuid.UUID(session_id),
        role=role,
        parts={"version": 1, "parts": [{"type": "text", "text": text}]},
        status=status,
        prompt_id=prompt_id,
        active=active,
        created_at=datetime(2024, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds),
    )
    db.add(message)
    db.commit()
    return message


def _chat(client: TestClient, db: Session) -> str:
    return _create_session(client, str(_add_project(db, _caller(db)).id))


def _regenerate(client: TestClient, session_id: str, message_id: uuid.UUID):
    return client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages/{message_id}/regenerate"
    )


def _activate(client: TestClient, session_id: str, message_id: uuid.UUID, index: int):
    return client.put(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages/{message_id}/active-version",
        json={"index": index},
    )


def _listed(client: TestClient, session_id: str) -> list[dict]:
    r = client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages")
    assert r.status_code == 200
    return r.json()


def _text(message: dict) -> str:
    return message["parts"]["parts"][0]["text"]


def _settle(db: Session, message_id: str, status: str, text: str = "") -> None:
    row = db.get(AgentMessage, uuid.UUID(message_id))
    db.refresh(row)
    row.status = status
    if text:
        row.parts = {"version": 1, "parts": [{"type": "text", "text": text}]}
    db.commit()


def _pair(db: Session, session_id: str, status: str = "complete"):
    prompt = _seed(db, session_id, "user", "q", seconds=0)
    reply = _seed(
        db, session_id, "assistant", "v1", prompt_id=prompt.id, status=status, seconds=1
    )
    return prompt, reply


def test_regenerating_the_last_reply_adds_a_second_version(
    client: TestClient, db: Session, specs: list
) -> None:
    session_id = _chat(client, db)
    _, reply = _pair(db, session_id)

    r = _regenerate(client, session_id, reply.id)

    assert r.status_code == 200
    new_id = r.json()["message_id"]
    assert new_id != str(reply.id)
    assert specs[0].prompt == "q"
    _settle(db, new_id, "complete", "v2")
    listed = _listed(client, session_id)
    assert [m["role"] for m in listed] == ["user", "assistant"]
    assert _text(listed[1]) == "v2"
    assert (listed[1]["version_index"], listed[1]["version_count"]) == (2, 2)


@pytest.mark.parametrize("status", ["error", "cancelled"])
def test_retrying_a_failed_reply_leaves_one_unversioned_reply(
    client: TestClient, db: Session, specs: list, status: str
) -> None:
    session_id = _chat(client, db)
    _, reply = _pair(db, session_id, status=status)

    new_id = _regenerate(client, session_id, reply.id).json()["message_id"]
    _settle(db, new_id, "complete", "v2")

    listed = _listed(client, session_id)
    assert [_text(m) for m in listed] == ["q", "v2"]
    assert listed[1]["version_index"] is None
    assert listed[1]["version_count"] is None


def test_switching_versions_flips_the_listing_and_the_next_history(
    client: TestClient, db: Session, specs: list
) -> None:
    session_id = _chat(client, db)
    _, reply = _pair(db, session_id)
    new_id = _regenerate(client, session_id, reply.id).json()["message_id"]
    _settle(db, new_id, "complete", "v2")

    assert _activate(client, session_id, uuid.UUID(new_id), 1).status_code == 204

    listed = _listed(client, session_id)
    assert _text(listed[1]) == "v1"
    assert (listed[1]["version_index"], listed[1]["version_count"]) == (1, 2)
    _seed(db, session_id, "user", "next", seconds=10)
    session = db.get(AgentMessage, reply.id).session
    db.refresh(session)
    contents = [h.get("content") for h in build_history(session)]
    assert "v1" in contents
    assert "v2" not in contents


def test_activating_the_active_version_is_a_no_op(
    client: TestClient, db: Session, specs: list
) -> None:
    session_id = _chat(client, db)
    _, reply = _pair(db, session_id)
    new_id = uuid.UUID(_regenerate(client, session_id, reply.id).json()["message_id"])
    _settle(db, str(new_id), "complete", "v2")

    assert _activate(client, session_id, new_id, 2).status_code == 204
    assert _text(_listed(client, session_id)[1]) == "v2"


def test_regenerate_while_a_row_streams_is_refused(
    client: TestClient, db: Session, specs: list
) -> None:
    session_id = _chat(client, db)
    prompt, reply = _pair(db, session_id)
    _seed(
        db,
        session_id,
        "assistant",
        "",
        prompt_id=prompt.id,
        status="streaming",
        active=False,
        seconds=2,
    )

    assert _regenerate(client, session_id, reply.id).status_code == 409
    assert _activate(client, session_id, reply.id, 1).status_code == 409


def test_regenerating_a_frozen_reply_is_refused(
    client: TestClient, db: Session, specs: list
) -> None:
    session_id = _chat(client, db)
    _, reply = _pair(db, session_id)
    newer = _seed(db, session_id, "user", "q2", seconds=5)
    _seed(db, session_id, "assistant", "a2", prompt_id=newer.id, seconds=6)

    assert _regenerate(client, session_id, reply.id).status_code == 409
    assert _activate(client, session_id, reply.id, 1).status_code == 409
    assert specs == []


def test_regenerating_a_superseded_version_is_refused(
    client: TestClient, db: Session, specs: list
) -> None:
    session_id = _chat(client, db)
    _, reply = _pair(db, session_id)
    new_id = _regenerate(client, session_id, reply.id).json()["message_id"]
    _settle(db, new_id, "complete", "v2")

    assert _regenerate(client, session_id, reply.id).status_code == 409


def test_an_index_outside_the_versions_is_unprocessable(
    client: TestClient, db: Session, specs: list
) -> None:
    session_id = _chat(client, db)
    _, reply = _pair(db, session_id)
    new_id = uuid.UUID(_regenerate(client, session_id, reply.id).json()["message_id"])
    _settle(db, str(new_id), "complete", "v2")

    assert _activate(client, session_id, new_id, 3).status_code == 422
    assert _activate(client, session_id, new_id, 0).status_code == 422


def test_a_rating_stays_with_its_version(
    client: TestClient, db: Session, specs: list
) -> None:
    session_id = _chat(client, db)
    _, reply = _pair(db, session_id)
    rate = f"{AGENT_PREFIX}/sessions/{session_id}/messages/{{}}/feedback"
    body = {"rating": 1, "tags": [], "comment": None}
    assert client.put(rate.format(reply.id), json=body).status_code == 200

    new_id = _regenerate(client, session_id, reply.id).json()["message_id"]
    _settle(db, new_id, "complete", "v2")

    assert db.scalars(select(Feedback.message_id)).one() == reply.id
    assert _listed(client, session_id)[1]["rating"] is None
    # A superseded version is no longer part of the conversation to snapshot.
    assert client.put(rate.format(reply.id), json=body).status_code == 422


def test_regenerating_an_event_reply_reuses_the_event_as_prompt(
    client: TestClient, db: Session, specs: list
) -> None:
    session_id = _chat(client, db)
    event = _seed(db, session_id, "event", "run finished", seconds=0)
    reply = _seed(db, session_id, "assistant", "r1", prompt_id=event.id, seconds=1)

    assert _regenerate(client, session_id, reply.id).status_code == 200

    assert specs[0].prompt == "run finished"
    roles = db.scalars(select(AgentMessage.role)).all()
    assert sorted(roles) == ["assistant", "assistant", "event"]


def test_regenerating_in_an_unknown_session_is_not_found(
    client: TestClient, db: Session, specs: list
) -> None:
    r = _regenerate(client, str(uuid.uuid4()), uuid.uuid4())

    assert r.status_code == 404


def test_the_active_reply_index_rejects_a_second_active_reply_to_one_prompt(
    client: TestClient, db: Session
) -> None:
    session_id = _chat(client, db)
    prompt, _ = _pair(db, session_id)
    db.add(
        AgentMessage(
            session_id=uuid.UUID(session_id),
            role="assistant",
            parts={},
            status="complete",
            prompt_id=prompt.id,
            active=True,
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_a_regenerate_losing_the_active_reply_race_is_refused_and_keeps_the_reply(
    client: TestClient, db: Session
) -> None:
    session_id = _chat(client, db)
    _, reply = _pair(db, session_id)
    session = db.get(AgentSession, uuid.UUID(session_id))
    real_flush = db.flush

    def flush(*args: object, **kwargs: object) -> None:
        # The second flush inserts the new reply: a concurrent regenerate won.
        if any(isinstance(o, AgentMessage) for o in db.new):
            raise IntegrityError(
                "INSERT", {}, Exception("uq_agent_messages_active_reply")
            )
        real_flush(*args, **kwargs)

    with (
        patch.object(db, "flush", flush),
        pytest.raises(TurnInProgressError),
    ):
        open_regenerate_turn(db, session, reply.id, uuid.uuid4())

    db.expire_all()
    # The rollback also undoes the old reply's deactivation.
    assert db.get(AgentMessage, reply.id).active is True
