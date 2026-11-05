"""Two api replicas on one database and one turn log: a turn started on one is run by
the worker, served from the other, and cancelled from the other."""

import pytest
from fastapi import APIRouter, FastAPI

from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import OPEN_STATUSES, MessageStatus
from pypsa_app.backend.services.agent.session_log import (
    ZERO_ID,
    log_order,
)
from tests.support.fakes.fakellm_endpoint import make_fakellm_ready
from tests.support.turn_api import (
    AGENT_PREFIX,
    WAIT,
    Tail,
    new_chat_session,
    post_message,
    status_of,
    viewer,
)
from tests.support.users import admin_user, authenticate_as
from tests.support.waiting import async_wait_for
from tests.support.worker import serving_worker


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((agent_router, AGENT_PREFIX),)


@pytest.fixture
def replicas(app: FastAPI, fakellm_server: str) -> tuple[FastAPI, FastAPI]:
    a = app
    make_fakellm_ready(fakellm_server)
    b = FastAPI()
    install_exception_handlers(b)
    b.include_router(agent_router, prefix=AGENT_PREFIX)
    # The same state the `app` world gives A; only the turn log is shared.
    b.state.session_log = a.state.session_log
    with new_session() as db:
        user = admin_user(db)
    for replica in (a, b):
        authenticate_as(replica, user)
    return a, b


async def test_a_turn_started_on_one_replica_is_served_and_cancelled_from_the_other(
    replicas: tuple[FastAPI, FastAPI],
) -> None:
    a, b = replicas
    session_id = new_chat_session()
    async with (
        serving_worker(
            kinds=frozenset({"turn"}),
            log=a.state.session_log,
            exec=None,
        ),
        viewer(a) as client_a,
        viewer(b) as client_b,
    ):
        message_id = await post_message(client_a, session_id, "!hold 30")
        await _streaming(a, session_id)
        tail = Tail(client_b, session_id)
        await tail.started()

        cancelled = await client_b.post(f"{AGENT_PREFIX}/sessions/{session_id}/cancel")
        assert cancelled.json() == {"cancelled": True}
        frames = await tail.settled()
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

    last = frames[-1][2]["message"]
    assert (last["id"], last["status"]) == (str(message_id), "cancelled")
    assert status_of(message_id) == MessageStatus.CANCELLED


async def test_a_late_joiners_view_carries_the_streaming_parts_and_a_seq(
    replicas: tuple[FastAPI, FastAPI],
) -> None:
    a, b = replicas
    session_id = new_chat_session()
    async with (
        serving_worker(
            kinds=frozenset({"turn"}),
            log=a.state.session_log,
            exec=None,
        ),
        viewer(a) as client_a,
        viewer(b) as client_b,
    ):
        message_id = await post_message(client_a, session_id, "!hold 30")
        await _streaming(a, session_id)
        view = (await client_b.get(f"{AGENT_PREFIX}/sessions/{session_id}")).json()
        await client_b.post(f"{AGENT_PREFIX}/sessions/{session_id}/cancel")
        later = await a.state.session_log.wait_after(session_id, view["seq"], WAIT)

    open_row = next(m for m in view["messages"] if m["id"] == str(message_id))
    assert open_row["status"] == "streaming"
    assert open_row["parts"]["parts"][0]["text"]
    assert log_order(view["seq"]) > log_order(ZERO_ID)
    assert later
    assert all(log_order(f.id) > log_order(view["seq"]) for f in later)


async def _streaming(app: FastAPI, session_id) -> None:
    async def _text_started() -> bool | None:
        entries = await app.state.session_log.read_after(session_id, ZERO_ID)
        return True if any(e.event == "text-delta" for e in entries) else None

    await async_wait_for(
        _text_started, timeout=WAIT, interval=0.05, message="no text streamed"
    )
