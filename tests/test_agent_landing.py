"""The landing state a turn starts from: the project's networks and its specs."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.models import Network
from pypsa_app.backend.services.agent.artifacts import ensure_specs
from pypsa_app.backend.services.agent.landing import landing_state, project_networks
from pypsa_app.backend.services.project_workdir import create_session_dir
from tests.helpers.networks import add_network, solved, write_record_network
from tests.test_agent_bundle import AGENT_PREFIX, KNOWLEDGE_ROOT, _system_session

if TYPE_CHECKING:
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
    db: Session, tmp_path: Path, make_record, sample_network: pypsa.Network
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    create_session_dir(project, session.id)
    unsolved = add_network(
        db, project, name="raw", record_path=str(make_record(tmp_path / "raw"))
    )
    costed = sample_network.copy()
    costed.generators["marginal_cost"] = 1.0
    costed.add("Load", "l0", bus="b0", p_set=1.0)
    solved_id = write_record_network(solved(costed), tmp_path)
    solved_row = db.get(Network, solved_id)
    assert solved_row is not None
    solved_row.project_id = project.id
    solved_row.name = "opt"
    db.commit()
    add_network(db, project, name="gone")

    state = landing_state(db, project, session.id)

    by_name = {n["name"]: n for n in state.networks}
    assert by_name["raw"]["id"] == str(unsolved.id)
    assert by_name["raw"]["solved"] is False
    assert by_name["raw"]["snapshots"] is None
    assert by_name["opt"]["solved"] is True
    assert by_name["gone"]["record_missing"] is True
    assert by_name["gone"]["solved"] is False
    assert state.specs is None


@pytest.mark.usefixtures("app")
def test_landing_state_carries_the_specs_once_scaffolded(
    db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    create_session_dir(project, session.id)
    ensure_specs(project, session.id)

    state = landing_state(db, project, session.id)

    assert state.networks == []
    assert state.specs is not None
    assert "schema_version" in state.specs


@pytest.mark.usefixtures("app")
def test_project_networks_are_scoped_to_the_project(
    db: Session, tmp_path: Path
) -> None:
    _user, project, _session = _system_session(db, tmp_path)
    _user2, other, _session2 = _system_session(db, tmp_path / "other")
    add_network(db, project, name="mine")
    add_network(db, other, name="theirs")

    assert [n["name"] for n in project_networks(db, project)] == ["mine"]
