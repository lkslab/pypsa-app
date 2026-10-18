"""`start_turn`, the one way a turn starts, chat and monitor resume alike: the
queued row and its `turn` job commit together and the worker takes it from there.
"""

import uuid

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Job,
    MessageStatus,
    MonitorKind,
    Run,
    RunStatus,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent import llm
from pypsa_app.backend.services.agent.monitors import (
    arm_monitor,
    claim_deliveries,
    evaluate_monitors,
)
from pypsa_app.backend.services.agent.resume import start_resume_turn
from pypsa_app.backend.services.agent.turn_open import (
    AssistantUnavailableError,
    open_interactive_turn,
    start_turn,
)
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent_llm import seed_agent_models, stub_models_fetch
from tests.helpers.users import add_project, admin_user

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


@pytest.fixture(autouse=True)
def _isolate_discovery():
    llm._discovery_cache.clear()
    yield
    llm._discovery_cache.clear()


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        agent_app_url="http://api",
    )


def _ready(monkeypatch: pytest.MonkeyPatch) -> None:
    with new_session() as db:
        runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
        stub_models_fetch(monkeypatch, {"data": [{"id": "m1"}]})
        seed_agent_models(db, "m1")


def _new_session() -> uuid.UUID:
    with new_session() as db:
        user = admin_user(db)
        project = add_project(db, user)
        session = AgentSession(user_id=user.id, project_id=project.id, name="chat")
        db.add(session)
        db.commit()
        return session.id


def _status(message_id: uuid.UUID) -> MessageStatus | None:
    with new_session() as db:
        row = db.get(AgentMessage, message_id)
        return None if row is None else row.status


def _opener(session_id: uuid.UUID, opened: list[uuid.UUID] | None = None):
    def open_fn(message_id: uuid.UUID) -> bool:
        if opened is not None:
            opened.append(message_id)
        with new_session() as db:
            session = db.get(AgentSession, session_id)
            return open_interactive_turn(db, session, "hi", message_id)

    return open_fn


def _job(message_id: uuid.UUID) -> Job | None:
    with new_session() as db:
        return db.scalar(
            select(Job).where(Job.kind == "turn", Job.ref_id == message_id)
        )


def test_a_started_turn_commits_its_queued_row_and_its_job(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready(monkeypatch)
    session_id = _new_session()

    message_id = start_turn(_opener(session_id))

    assert message_id is not None
    assert _status(message_id) == MessageStatus.QUEUED
    job = _job(message_id)
    assert job is not None
    assert job.done_at is None
    assert job.group_key == f"session:{session_id}"


def test_a_turn_that_fails_to_open_adds_nothing(app: FastAPI) -> None:
    """No assistant is configured yet, so the open step refuses."""
    session_id = _new_session()
    opened: list[uuid.UUID] = []

    with pytest.raises(AssistantUnavailableError):
        start_turn(_opener(session_id, opened))

    assert _status(opened[0]) is None
    assert _job(opened[0]) is None


def test_a_nothing_to_open_returns_none(app: FastAPI) -> None:
    assert start_turn(lambda _id: False) is None


async def test_a_resume_turn_starts_through_the_same_path(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready(monkeypatch)
    session_id = _new_session()
    with new_session() as db:
        session = db.get(AgentSession, session_id)
        run = Run(
            id=uuid.uuid4(),
            project_id=session.project_id,
            workflow="pypsa-eur",
            status=RunStatus.COMPLETED,
            exit_code=0,
        )
        db.add(run)
        db.commit()
        arm_monitor(
            db,
            session=session,
            kind=MonitorKind.RUN,
            subject_id=run.id,
            name="a.yaml",
            message="watching",
        )
    await evaluate_monitors()
    (delivery,) = claim_deliveries()

    start_resume_turn(delivery)

    with new_session() as db:
        message_id = db.scalar(
            select(AgentMessage.id).where(
                AgentMessage.session_id == session_id,
                AgentMessage.role == "assistant",
            )
        )
    assert _status(message_id) == MessageStatus.QUEUED
    assert _job(message_id) is not None
