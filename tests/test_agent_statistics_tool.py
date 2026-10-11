"""The agent's statistics tool and the back channel it posts to."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from agent.tools import STATISTICS_ROW_CAP, TurnDeps, core_toolset, statistics_impl
from agent_contract.schemas import ProjectDirInfo
from agent_contract.statistics import StatisticsFilters, StatisticsParams
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.api.routes.agent.backchannel import (
    statistics as backchannel_statistics,
)
from pypsa_app.backend.services.statistics.engine import compute_statistics
from pypsa_app.backend.services.statistics.query import StatisticsQuery
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent import mint_turn
from tests.helpers.networks import (
    add_network,
    add_recorded_network,
    dispatch_network,
    solved,
)
from tests.helpers.users import add_project, add_user

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
STATISTICS_BACKCHANNEL = "http://app:8000/api/v1/agent/statistics"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"
NETWORK_ID = "22222222-3333-4444-5555-666666666666"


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


def _table(rows: int, total: int | None = None) -> dict:
    return {
        "total_rows": rows if total is None else total,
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
        StatisticsParams(
            metric="supply",
            groupby=["carrier"],
            filters=StatisticsFilters(carrier="wind"),
            groupby_time="sum",
        ),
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

    result = await statistics_impl(
        deps, [NETWORK_ID], StatisticsParams(metric="supply")
    )

    assert len(result["rows"]) == STATISTICS_ROW_CAP == 200
    assert result["total_rows"] == 205
    assert result["truncated"] is True


@respx.mock
async def test_tool_reports_the_back_channels_full_row_count(deps: TurnDeps) -> None:
    respx.post(STATISTICS_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json=_table(STATISTICS_ROW_CAP, 5000))
    )

    result = await statistics_impl(
        deps, [NETWORK_ID], StatisticsParams(metric="supply")
    )

    assert len(result["rows"]) == STATISTICS_ROW_CAP
    assert result["total_rows"] == 5000
    assert result["truncated"] is True


@respx.mock
async def test_tool_refusal_returns_the_detail_as_an_error(deps: TurnDeps) -> None:
    respx.post(STATISTICS_BACKCHANNEL).mock(
        return_value=httpx.Response(422, json={"detail": "groupby: unknown grouper"})
    )

    result = await statistics_impl(
        deps, [NETWORK_ID], StatisticsParams(metric="supply", groupby=["nope"])
    )

    assert result == {"error": "groupby: unknown grouper"}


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


@pytest.fixture(scope="module")
def solved_network() -> object:
    return solved(dispatch_network())


def _post(agent_client: TestClient, token: str, body: dict):
    return agent_client.post(
        f"{AGENT_PREFIX}/statistics",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
    )


def test_back_channel_returns_the_engine_table(
    agent_client: TestClient, db: Session, tmp_path: Path, solved_network
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    network = add_recorded_network(db, project, tmp_path, solved_network)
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
    assert got["total_rows"] == len(expected.frame)


def test_back_channel_sends_only_the_first_rows_and_the_full_count(
    agent_client: TestClient,
    db: Session,
    tmp_path: Path,
    solved_network,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert backchannel_statistics.AGENT_ROWS == STATISTICS_ROW_CAP == 200
    user = add_user(db)
    project = add_project(db, user)
    network = add_recorded_network(db, project, tmp_path, solved_network)
    token, _session = mint_turn(db, user, project)
    body = {"metric": "supply", "networks": [str(network.id)], "groupby_time": "none"}
    expected = compute_statistics(StatisticsQuery(**body), [Path(network.record_path)])
    monkeypatch.setattr(backchannel_statistics, "AGENT_ROWS", 2)
    assert len(expected.frame) > 2

    got = _post(agent_client, token, body).json()

    assert got["total_rows"] == len(expected.frame)
    assert all(len(column) == 2 for column in got["columns"].values())
    assert got["columns"]["value"] == pytest.approx(
        expected.frame["value"].tolist()[:2]
    )


def test_back_channel_refuses_a_list_with_another_projects_network(
    agent_client: TestClient, db: Session, tmp_path: Path, solved_network
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    own = add_recorded_network(db, project, tmp_path, solved_network)
    other = add_recorded_network(
        db, add_project(db, add_user(db)), tmp_path, solved_network
    )
    token, _session = mint_turn(db, user, project)

    r = _post(
        agent_client,
        token,
        {"metric": "supply", "networks": [str(own.id), str(other.id)]},
    )

    assert r.status_code == 404, r.text
    assert r.json()["detail"] == "Network not found"


def test_back_channel_hides_a_network_whose_record_is_gone(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    gone = add_network(db, project)
    token, _session = mint_turn(db, user, project)

    r = _post(agent_client, token, {"metric": "supply", "networks": [str(gone.id)]})

    assert r.status_code == 404, r.text
    assert r.json()["detail"] == "Network not found"


def test_back_channel_hides_another_projects_network(
    agent_client: TestClient, db: Session, tmp_path: Path, solved_network
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    other = add_recorded_network(
        db, add_project(db, add_user(db)), tmp_path, solved_network
    )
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
        deps,
        [NETWORK_ID],
        StatisticsParams(metric="installed_capacity", groupby=False, storage=True),
    )

    assert json.loads(route.calls.last.request.content) == {
        "metric": "installed_capacity",
        "networks": [NETWORK_ID],
        "groupby": False,
        "storage": True,
    }


@respx.mock
async def test_tool_passes_drop_zero_false_and_a_window(deps: TurnDeps) -> None:
    route = respx.post(STATISTICS_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json=_table(1))
    )
    params = StatisticsParams.model_validate(
        {
            "metric": "supply",
            "drop_zero": False,
            "window": {"start": "2013-01-01T00:00:00", "end": "2013-02-01T00:00:00"},
        }
    )

    await statistics_impl(deps, [NETWORK_ID], params)

    assert json.loads(route.calls.last.request.content) == {
        "networks": [NETWORK_ID],
        "metric": "supply",
        "drop_zero": False,
        "window": {"start": "2013-01-01T00:00:00", "end": "2013-02-01T00:00:00"},
    }


@respx.mock
async def test_tool_refusal_of_a_metric_option_comes_back_verbatim(
    deps: TurnDeps,
) -> None:
    respx.post(STATISTICS_BACKCHANNEL).mock(
        return_value=httpx.Response(
            422, json={"detail": "storage: is not an option of opex"}
        )
    )

    result = await statistics_impl(
        deps, [NETWORK_ID], StatisticsParams(metric="opex", storage=True)
    )

    assert result == {"error": "storage: is not an option of opex"}


def test_tool_schema_is_networks_plus_the_shared_params() -> None:
    tool = core_toolset.tools["statistics"]
    schema = tool.function_schema.json_schema
    assert set(schema["properties"]) == {"networks", "query"}
    query = schema["properties"]["query"]
    query = (
        schema["$defs"][query["$ref"].rsplit("/", 1)[1]] if "$ref" in query else query
    )
    assert set(query["properties"]) == set(StatisticsParams.model_fields)
