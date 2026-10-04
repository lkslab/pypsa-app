"""The agent's statistics tool and the back channel it posts to."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from pydantic_ai import ModelRetry

from agent.schemas import ProjectDirInfo
from agent.tools import STATISTICS_ROW_CAP, TurnDeps, statistics_impl
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.models import (
    Network,
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.services.record import write_network_record
from pypsa_app.backend.services.statistics.engine import compute_statistics
from pypsa_app.backend.services.statistics.query import StatisticsQuery
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent import mint_turn
from tests.helpers.networks import dispatch_network, solved

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.prefect

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
STATISTICS_BACKCHANNEL = "http://app:8000/api/v1/agent/statistics"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"
NETWORK_ID = "22222222-3333-4444-5555-666666666666"


# --- tool -----------------------------------------------------------------


@pytest.fixture
async def deps(tmp_path: Path):
    workdir = tmp_path / "projects" / PROJECT_ID
    workdir.mkdir(parents=True)
    project = ProjectDirInfo(
        project_id=PROJECT_ID, workflow_url="http://repo", workdir=str(workdir)
    )
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000", turn_token="tok", http=http, project=project
        )


def _table(rows: int) -> dict:
    return {
        "metric": "supply",
        "unit": "MWh",
        "dimensions": ["carrier"],
        "columns": {
            "carrier": [f"c{i}" for i in range(rows)],
            "value": [float(i) for i in range(rows)],
        },
    }


@respx.mock
async def test_tool_posts_the_query_and_shows_the_table(deps: TurnDeps) -> None:
    route = respx.post(STATISTICS_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json=_table(3))
    )

    result = await statistics_impl(
        deps,
        [NETWORK_ID],
        "supply",
        groupby=["carrier"],
        carrier="wind",
        bus_carrier=None,
        at_port=None,
        components=None,
        groupby_time="sum",
        step=None,
        storage=False,
        cost_types=None,
        direction=None,
        weighting=None,
    )

    assert json.loads(route.calls.last.request.content) == {
        "metric": "supply",
        "networks": [NETWORK_ID],
        "groupby": ["carrier"],
        "filters": {"carrier": "wind"},
        "groupby_time": "sum",
    }
    assert result == {
        "metric": "supply",
        "unit": "MWh",
        "columns": ["carrier", "value"],
        "rows": [["c0", 0.0], ["c1", 1.0], ["c2", 2.0]],
        "total_rows": 3,
        "truncated": False,
    }


@respx.mock
async def test_tool_truncates_at_200_rows(deps: TurnDeps) -> None:
    respx.post(STATISTICS_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json=_table(STATISTICS_ROW_CAP + 5))
    )

    result = await statistics_impl(deps, [NETWORK_ID], "supply")

    assert len(result["rows"]) == STATISTICS_ROW_CAP == 200
    assert result["total_rows"] == 205
    assert result["truncated"] is True


@respx.mock
async def test_tool_refusal_is_retried_with_the_detail(deps: TurnDeps) -> None:
    respx.post(STATISTICS_BACKCHANNEL).mock(
        return_value=httpx.Response(422, json={"detail": "groupby: unknown grouper"})
    )

    with pytest.raises(ModelRetry, match="unknown grouper"):
        await statistics_impl(deps, [NETWORK_ID], "supply", groupby=["nope"])


# --- back channel ---------------------------------------------------------


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        agent_llm_api_key="sk-test",
    )


@pytest.fixture
def agent_client(app: FastAPI) -> TestClient:
    return TestClient(app)


def _add_user(db: Session) -> User:
    user = User(
        username=f"u-{uuid.uuid4().hex[:8]}",
        role=UserRole.MEMBER,
        status=UserStatus.ACTIVE,
    )
    db.add(user)
    db.commit()
    return user


def _add_project(db: Session, owner: User) -> Project:
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def _add_network(db: Session, project: Project, tmp_path: Path) -> Network:
    record_path = tmp_path / "records" / uuid.uuid4().hex
    write_network_record(solved(dispatch_network()), record_path)
    network = Network(
        project_id=project.id,
        name="net",
        filename="net.nc",
        record_path=str(record_path),
    )
    db.add(network)
    db.commit()
    db.refresh(network)
    return network


def _post(agent_client: TestClient, token: str, body: dict):
    return agent_client.post(
        f"{AGENT_PREFIX}/statistics",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
    )


def test_back_channel_returns_the_engine_table(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    network = _add_network(db, project, tmp_path)
    token, _session = mint_turn(db, user, project)
    body = {"metric": "supply", "networks": [str(network.id)], "groupby_time": "none"}

    r = _post(agent_client, token, body)

    assert r.status_code == 200, r.text
    expected = compute_statistics(StatisticsQuery(**body), [Path(network.record_path)])
    got = r.json()
    assert got["metric"] == "supply"
    assert got["unit"] == expected.unit
    assert got["dimensions"] == list(expected.dimensions)
    assert got["columns"]["value"] == pytest.approx(expected.frame["value"].tolist())
    assert len(got["columns"]["value"]) > 0


def test_back_channel_hides_another_projects_network(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    other = _add_network(db, _add_project(db, _add_user(db)), tmp_path)
    token, _session = mint_turn(db, user, project)

    r = _post(
        agent_client,
        token,
        {"metric": "supply", "networks": [str(other.id)]},
    )

    assert r.status_code == 404, r.text
    assert r.json()["detail"] == "Network not found"


def test_back_channel_refuses_an_invalid_turn_token(agent_client: TestClient) -> None:
    r = _post(
        agent_client,
        "not-a-token",
        {"metric": "supply", "networks": [NETWORK_ID]},
    )

    assert r.status_code == 401


@respx.mock
async def test_tool_passes_groupby_false_and_drops_unset_options(
    deps: TurnDeps,
) -> None:
    route = respx.post(STATISTICS_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json=_table(1))
    )

    await statistics_impl(
        deps, [NETWORK_ID], "installed_capacity", groupby=False, storage=True
    )

    assert json.loads(route.calls.last.request.content) == {
        "metric": "installed_capacity",
        "networks": [NETWORK_ID],
        "groupby": False,
        "storage": True,
    }
