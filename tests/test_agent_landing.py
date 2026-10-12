"""The landing state a turn starts from: the project's networks and its specs."""

from __future__ import annotations

import os
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.kernel.workdir import create_session_dir, project_dir
from pypsa_app.backend.models import AgentMessage, utcnow
from pypsa_app.backend.services.agent.artifacts import ensure_specs
from pypsa_app.backend.services.agent.landing import (
    landing_state,
    last_reply_at,
    project_networks,
)
from tests.helpers.networks import add_network, add_record_network, solved, stamp_record
from tests.test_agent_bundle import AGENT_PREFIX, KNOWLEDGE_ROOT, _system_session

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    import pypsa
    from fastapi import FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        knowledge_root=KNOWLEDGE_ROOT,
    )


@pytest.mark.usefixtures("app")
def test_landing_state_lists_networks_with_their_solved_flag(
    db: Session, tmp_path: Path, sample_network: pypsa.Network
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    create_session_dir(project, session.id)
    raw = add_network(project, name="raw")
    costed = sample_network.copy()
    costed.generators["marginal_cost"] = 1.0
    costed.add("Load", "l0", bus="b0", p_set=1.0)
    opt_rel = "networks/opt.record"
    add_record_network(project, opt_rel, solved(costed))
    stamp_record(project, opt_rel, name="opt")

    state = landing_state(db, project, session.id)

    by_name = {n["name"]: n for n in state.networks}
    assert by_name["raw"]["path"] == raw
    assert by_name["raw"]["solved"] is False
    assert by_name["raw"]["snapshots"] == {
        "count": 1,
        "start": None,
        "end": None,
        "freq": None,
    }
    assert by_name["opt"]["solved"] is True
    assert state.specs is None


@pytest.mark.usefixtures("app")
def test_landing_state_carries_the_specs_once_scaffolded(
    db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    create_session_dir(project, session.id)
    ensure_specs(session)

    state = landing_state(db, project, session.id)

    assert state.networks == []
    assert state.specs is not None
    assert "schema_version" in state.specs


def _reply(db: Session, session_id, *, completed_at: datetime | None) -> None:
    db.add(
        AgentMessage(
            session_id=session_id,
            role="assistant",
            parts={},
            status="complete",
            completed_at=completed_at,
        )
    )
    db.commit()


@pytest.mark.usefixtures("app")
def test_landing_state_marks_networks_added_since_the_last_reply(
    db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    create_session_dir(project, session.id)
    before = add_network(project, name="before")
    old = (utcnow() - timedelta(minutes=5)).timestamp()
    os.utime(project_dir(project) / before, (old, old))

    # A first turn: nothing has replied yet, so nothing is new.
    assert last_reply_at(db, session.id) is None
    assert [
        n["new_since_reply"] for n in landing_state(db, project, session.id).networks
    ] == [False]

    # The turn's own streaming row never counts as a reply.
    db.add(
        AgentMessage(
            session_id=session.id, role="assistant", parts={}, status="streaming"
        )
    )
    db.commit()
    assert last_reply_at(db, session.id) is None

    _reply(db, session.id, completed_at=utcnow() - timedelta(seconds=1))
    add_network(project, name="after")

    by_name = {n["name"]: n for n in landing_state(db, project, session.id).networks}
    assert by_name["before"]["new_since_reply"] is False
    assert by_name["after"]["new_since_reply"] is True
    # Without a session (the agent's own network listing) nothing is marked.
    assert all(not n["new_since_reply"] for n in project_networks(project))


@pytest.mark.usefixtures("app")
def test_project_networks_are_scoped_to_the_project(
    db: Session, tmp_path: Path
) -> None:
    _user, project, _session = _system_session(db, tmp_path)
    _user2, other, _session2 = _system_session(db, tmp_path / "other")
    add_network(project, name="mine")
    add_network(other, name="theirs")

    assert [n["name"] for n in project_networks(project)] == ["mine"]
