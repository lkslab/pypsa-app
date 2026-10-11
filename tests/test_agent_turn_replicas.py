"""Two api replicas on one database and one turn log: a turn started on one is
served and cancelled from the other."""

import asyncio
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI

from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import MessageStatus
from pypsa_app.backend.services.agent import llm
from pypsa_app.backend.services.agent.turn_log import MemoryTurnLog
from pypsa_app.backend.services.reports.cell_runs import ReportRunRegistry
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from tests.helpers.fake_agent import FakeAgent, Pause, delta
from tests.helpers.turn_api import (
    AGENT_PREFIX,
    WAIT,
    Tail,
    make_ready,
    new_chat_session,
    post_message,
    status_of,
    viewer,
)
from tests.helpers.users import admin_user, cookie_or_bearer_as
from tests.helpers.waiting import async_wait_for


@pytest.fixture(autouse=True)
def _isolate_discovery() -> None:
    llm._discovery_cache.clear()


@pytest.fixture
def replicas(app_factory, monkeypatch: pytest.MonkeyPatch) -> tuple[FastAPI, FastAPI]:
    a = app_factory(
        (agent_router, AGENT_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        agent_app_url="http://api",
    )
    make_ready(monkeypatch)
    a.state.turn_log = MemoryTurnLog()
    b = FastAPI()
    install_exception_handlers(b)
    b.include_router(agent_router, prefix=AGENT_PREFIX)
    # The same state the factory gives A; only the turn log is shared.
    b.state.backend_registry = BackendRegistry()
    b.state.report_runs = ReportRunRegistry()
    b.state.turn_log = a.state.turn_log
    with new_session() as db:
        user = admin_user(db)
    for app in (a, b):
        cookie_or_bearer_as(app, user)
    return a, b


@pytest.fixture
async def fake(replicas: tuple[FastAPI, FastAPI]) -> AsyncIterator[FakeAgent]:
    agent = FakeAgent(replicas[0])
    agent.configure()
    yield agent
    await agent.aclose()


async def test_a_turn_started_on_one_replica_is_served_and_cancelled_from_the_other(
    replicas: tuple[FastAPI, FastAPI], fake: FakeAgent
) -> None:
    a, b = replicas
    fake.script = [delta("a"), Pause(asyncio.Event())]
    session_id = new_chat_session()
    async with viewer(a) as client_a, viewer(b) as client_b:
        message_id = await post_message(client_a, session_id)
        await async_wait_for(
            lambda: (
                any(e.event == "text-delta" for p in fake.pushes for e in p.events)
                or None
            ),
            timeout=WAIT,
        )
        tail = Tail(client_b, session_id, message_id)
        await tail.started()

        cancelled = await client_b.post(f"{AGENT_PREFIX}/sessions/{session_id}/cancel")
        assert cancelled.json() == {"cancelled": True}
        frames = await tail.finished()
        await fake.settled()

    names = [event for _seq, event, _data in frames]
    assert names[0] == "snapshot"
    assert next(d for _s, e, d in frames if e == "error")["kind"] == "cancelled"
    assert names[-1] == "done"
    assert status_of(message_id) == MessageStatus.CANCELLED
