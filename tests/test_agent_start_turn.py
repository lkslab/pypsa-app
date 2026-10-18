"""`start_turn`, the one way a turn starts, chat and monitor resume alike: the
row commits, the request is built and handed to the agent, and a failure after
the commit settles the row ERROR through `fail_turn`.

The window between the commit and the hand-over is held open by a gated open
step.
"""

import asyncio
import threading
import uuid

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from agent_contract.schemas import TurnRequest
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    MessageStatus,
    MonitorKind,
    Run,
    RunStatus,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent import llm, turn_open
from pypsa_app.backend.services.agent.errors import AgentServiceError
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
from pypsa_app.backend.services.agent.turn_spec import TurnSpec
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent_llm import seed_agent_models, stub_models_fetch
from tests.helpers.users import add_project, admin_user

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
WAIT = 5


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


@pytest.fixture
def handed(monkeypatch: pytest.MonkeyPatch) -> list[TurnRequest]:
    """Every request handed to the agent, in order; no turn runs."""
    requests: list[TurnRequest] = []

    async def fake_start(request: TurnRequest) -> None:
        requests.append(request)

    monkeypatch.setattr(turn_open, "start_agent_turn", fake_start)
    return requests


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
    def open_fn(message_id: uuid.UUID) -> TurnSpec:
        if opened is not None:
            opened.append(message_id)
        with new_session() as db:
            session = db.get(AgentSession, session_id)
            return open_interactive_turn(db, session, "hi", message_id)

    return open_fn


async def test_a_started_turn_commits_its_row_and_hands_the_request_over(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, handed: list[TurnRequest]
) -> None:
    _ready(monkeypatch)
    session_id = _new_session()

    message_id = await start_turn(app.state.turn_log, _opener(session_id))

    assert _status(message_id) == MessageStatus.STREAMING
    (request,) = handed
    assert request.message_id == str(message_id)
    assert request.prompt == "hi"


async def test_a_cancelled_caller_still_hands_the_committed_turn_over(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, handed: list[TurnRequest]
) -> None:
    """Shielded: a caller cancelled between the commit and the hand-over cannot
    strand a streaming row that never reached the agent."""
    _ready(monkeypatch)
    session_id = _new_session()
    committed = threading.Event()
    release = threading.Event()
    message_ids: list[uuid.UUID] = []
    opener = _opener(session_id, message_ids)

    def gated(message_id: uuid.UUID) -> TurnSpec:
        spec = opener(message_id)
        committed.set()
        release.wait(WAIT)
        return spec

    started = asyncio.create_task(start_turn(app.state.turn_log, gated))
    assert await asyncio.to_thread(committed.wait, WAIT)
    started.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await started
    await asyncio.sleep(0.5)

    assert [r.message_id for r in handed] == [str(message_ids[0])]


async def test_a_turn_that_fails_to_open_hands_nothing_over(
    app: FastAPI, handed: list[TurnRequest]
) -> None:
    """No assistant is configured yet, so the open step refuses."""
    session_id = _new_session()
    opened: list[uuid.UUID] = []

    with pytest.raises(AssistantUnavailableError):
        await start_turn(app.state.turn_log, _opener(session_id, opened))

    assert handed == []
    assert _status(opened[0]) is None


async def test_a_nothing_to_open_returns_none(
    app: FastAPI, handed: list[TurnRequest]
) -> None:
    assert await start_turn(app.state.turn_log, lambda _id: None) is None
    assert handed == []


@pytest.mark.parametrize(
    ("failure", "kind", "message"),
    [
        (AgentServiceError(503, "Agent service is unreachable"), "service", None),
        (ValueError("x" * 1000), "internal", "ValueError: "),
    ],
    ids=["service", "internal"],
)
async def test_a_failure_after_the_commit_settles_the_row_in_error(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    kind: str,
    message: str | None,
) -> None:
    _ready(monkeypatch)
    session_id = _new_session()

    async def refuse(_request: TurnRequest) -> None:
        raise failure

    monkeypatch.setattr(turn_open, "start_agent_turn", refuse)
    log = app.state.turn_log

    message_id = await start_turn(log, _opener(session_id))

    assert _status(message_id) == MessageStatus.ERROR
    events = await log.read_after(message_id, 0)
    assert [e.event for e in events] == ["error", "done"]
    assert events[0].data["kind"] == kind
    text = events[0].data["message"]
    if message is None:
        assert text == "Agent service is unreachable"
    else:
        assert text.startswith(message)
        assert len(text) <= 500


async def test_a_resume_turn_starts_through_the_same_path(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, handed: list[TurnRequest]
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

    await start_resume_turn(delivery, app.state.turn_log)

    with new_session() as db:
        message_id = db.scalar(
            select(AgentMessage.id).where(
                AgentMessage.session_id == session_id,
                AgentMessage.role == "assistant",
            )
        )
    assert _status(message_id) == MessageStatus.STREAMING
    (request,) = handed
    assert request.message_id == str(message_id)
