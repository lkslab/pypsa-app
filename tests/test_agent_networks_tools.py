"""The network listing and the project-scoped access guard over the tools."""

import uuid

import pytest

from pypsa_app.backend.agent import networks_tools
from pypsa_app.backend.agent.calls import workflow_not_ready
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.models import User, UserStatus
from pypsa_app.backend.schemas.network import NetworkEntry, ProjectNetworkListResponse
from tests.helpers.agent import run_context
from tests.helpers.agent_services import stub_service

BASE_RUN = uuid.UUID("0000000a-0000-0000-0000-000000000001")


async def test_list_networks_returns_paths_and_states(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing = stub_service(
        monkeypatch,
        networks_tools,
        "list_project_networks",
        returns=ProjectNetworkListResponse(
            data=[
                NetworkEntry(
                    path="results/base.record",
                    state="ready",
                    name="base",
                    run_id=BASE_RUN,
                    source_path="results/base.nc",
                    version="1",
                    origin="converted",
                ),
                NetworkEntry(
                    path='weird "x"%.record',
                    state="ready",
                    name="weird",
                    origin="upload",
                ),
                NetworkEntry(
                    path="results/new.nc",
                    state="failed",
                    name="new",
                    error="not a network",
                    origin="converted",
                ),
                NetworkEntry(
                    path="results/slow.nc",
                    state="converting",
                    name="slow",
                    origin="converted",
                ),
            ]
        ),
    )

    result = await networks_tools.list_networks(run_context(deps))

    assert listing.called
    assert result == [
        {
            "path": "results/base.record",
            "state": "ready",
            "name": "base",
            "run_id": str(BASE_RUN),
            "ref": ':network{id="results/base.record"}',
        },
        {
            "path": 'weird "x"%.record',
            "state": "ready",
            "name": "weird",
            "ref": ':network{id="weird %22x%22%25.record"}',
        },
        {
            "path": "results/new.nc",
            "state": "failed",
            "name": "new",
            "error": "not a network",
        },
        {"path": "results/slow.nc", "state": "converting", "name": "slow"},
    ]


async def test_list_networks_of_a_deleted_project_is_an_error(
    engine_db, deps: TurnDeps
) -> None:
    from pypsa_app.backend.models import Project

    engine_db.delete(engine_db.get(Project, deps.project_id))
    engine_db.commit()

    result = await networks_tools.list_networks(run_context(deps))

    assert result == {"error": "Project not found"}


async def test_project_scoped_calls_after_the_user_is_disabled_are_refused(
    engine_db, deps: TurnDeps
) -> None:
    user = engine_db.get(User, deps.user_id)
    user.status = UserStatus.DISABLED
    engine_db.commit()

    not_ready = await workflow_not_ready(deps)

    assert not_ready == {
        "error": "Could not read the workflow status: Your account is disabled"
    }


def test_networks_family_text_teaches_the_rename_convention() -> None:
    networks = TREE.family("networks")
    assert "`-<Type>` suffix" in networks
    assert "names never change" in networks
    assert 'pypsa.Network("' in networks
