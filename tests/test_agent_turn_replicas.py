"""Two api replicas on one database and one turn log: a turn started on one is run by
the worker, served from the other, and cancelled from the other."""

import asyncio

import pytest
from fastapi import FastAPI

from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import MessageStatus
from pypsa_app.backend.services.agent import llm
from pypsa_app.backend.services.agent.status import OPEN_STATUSES
from pypsa_app.backend.services.agent.turn_log import MemoryTurnLog
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from runner.percall.runtime import DisabledRuntime
from tests.helpers.fakellm_server import make_fakellm_ready
from tests.helpers.turn_api import (
    AGENT_PREFIX,
    WAIT,
    Tail,
    new_chat_session,
    post_message,
    status_of,
    viewer,
)
from tests.helpers.users import admin_user, cookie_or_bearer_as
from tests.helpers.waiting import async_wait_for
from tests.helpers.worker import serving_worker


@pytest.fixture(autouse=True)
def _isolate_discovery() -> None:
    llm._discovery_cache.clear()


@pytest.fixture
def replicas(
    app_factory, monkeypatch: pytest.MonkeyPatch, fakellm_server: str
) -> tuple[FastAPI, FastAPI]:
    a = app_factory((agent_router, AGENT_PREFIX))
    make_fakellm_ready(monkeypatch, fakellm_server)
    a.state.turn_log = MemoryTurnLog()
    b = FastAPI()
    install_exception_handlers(b)
    b.include_router(agent_router, prefix=AGENT_PREFIX)
    # The same state the factory gives A; only the turn log is shared.
    b.state.backend_registry = BackendRegistry()
    b.state.turn_log = a.state.turn_log
    with new_session() as db:
        user = admin_user(db)
    for app in (a, b):
        cookie_or_bearer_as(app, user)
    return a, b


async def test_a_turn_started_on_one_replica_is_served_and_cancelled_from_the_other(
    replicas: tuple[FastAPI, FastAPI],
) -> None:
    a, b = replicas
    session_id = new_chat_session()
    async with (
        serving_worker(
            kinds=frozenset({"turn"}),
            log=a.state.turn_log,
            runtime=DisabledRuntime(),
            registry=BackendRegistry(),
        ),
        viewer(a) as client_a,
        viewer(b) as client_b,
    ):
        message_id = await post_message(client_a, session_id, "!hold 30")
        await _streaming(a, message_id)
        tail = Tail(client_b, session_id, message_id)
        await tail.started()

        cancelled = await client_b.post(f"{AGENT_PREFIX}/sessions/{session_id}/cancel")
        assert cancelled.json() == {"cancelled": True}
        frames = await tail.finished()
        await async_wait_for(
            lambda: (
                True
                if (status := status_of(message_id)) is not None
                and status not in OPEN_STATUSES
                else None
            ),
            timeout=WAIT,
            interval=0.05,
        )

    names = [event for _seq, event, _data in frames]
    assert names[0] == "snapshot"
    assert next(d for _s, e, d in frames if e == "error")["kind"] == "cancelled"
    assert names[-1] == "done"
    assert status_of(message_id) == MessageStatus.CANCELLED


async def _streaming(app: FastAPI, message_id) -> None:
    deadline = asyncio.get_running_loop().time() + WAIT
    while True:
        entries = await app.state.turn_log.read_after(message_id, 0)
        if any(e.event == "text-delta" for e in entries):
            return
        assert asyncio.get_running_loop().time() < deadline, "no text streamed"
        await asyncio.sleep(0.05)
