"""The agent's statistics tool and the service it calls."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.agent.project_tools import (
    STATISTICS_ROW_CAP,
    project_toolset,
    statistics_impl,
)
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.statistics import AgentStatisticsResponse
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent import workdir_actions
from recordstats.engine import compute_statistics
from recordstats.query import StatisticsQuery
from recordstats.vocabulary import StatisticsFilters, StatisticsParams
from tests.helpers.agent import deps_for
from tests.helpers.agent_services import Stub, stub_service
from tests.helpers.networks import add_record_network, dispatch_network, solved
from tests.helpers.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.agent.deps import TurnDeps
    from pypsa_app.backend.policy import Access

NETWORK_ID = "networks/grid.record"


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))


@pytest.fixture
def deps(engine_db, tmp_path: Path) -> TurnDeps:
    deps = deps_for(engine_db)
    workdir = tmp_path / "projects" / str(deps.project_id)
    workdir.mkdir(parents=True, exist_ok=True)
    deps.project = ProjectDirInfo(
        project_id=str(deps.project_id),
        workflow_url="http://repo",
        workdir=str(workdir),
    )
    return deps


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


def _serve(
    monkeypatch: pytest.MonkeyPatch,
    table: dict | None = None,
    *,
    raises: BaseException | None = None,
) -> Stub:
    """Stand in for the statistics service the tool calls."""
    return stub_service(
        monkeypatch,
        workdir_actions,
        "project_statistics",
        returns=None if table is None else AgentStatisticsResponse(**table),
        raises=raises,
    )


def _sent(stub: Stub) -> dict:
    _access, networks, query = stub.args
    return {"networks": networks, "query": query}


async def test_tool_posts_the_query_and_shows_the_table(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    route = _serve(monkeypatch, _table(3))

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

    assert _sent(route) == {
        "networks": [NETWORK_ID],
        "query": {
            "metric": "supply",
            "groupby": ["carrier"],
            "filters": {"carrier": "wind"},
            "groupby_time": "sum",
        },
    }
    assert result == {
        "metric": "supply",
        "unit": "MWh",
        "columns": ["carrier", "value"],
        "rows": [["c0", 0.0], ["c1", 1.0], ["c2", 2.0]],
        "total_rows": 3,
        "truncated": False,
    }


async def test_tool_truncates_at_200_rows(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, _table(STATISTICS_ROW_CAP + 5))

    result = await statistics_impl(
        deps, [NETWORK_ID], StatisticsParams(metric="supply")
    )

    assert len(result["rows"]) == STATISTICS_ROW_CAP == 200
    assert result["total_rows"] == 205
    assert result["truncated"] is True


async def test_tool_reports_the_services_full_row_count(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, _table(STATISTICS_ROW_CAP, 5000))

    result = await statistics_impl(
        deps, [NETWORK_ID], StatisticsParams(metric="supply")
    )

    assert len(result["rows"]) == STATISTICS_ROW_CAP
    assert result["total_rows"] == 5000
    assert result["truncated"] is True


async def test_tool_refusal_returns_the_detail_as_an_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, raises=DomainError("groupby: unknown grouper", status_code=422))

    result = await statistics_impl(
        deps, [NETWORK_ID], StatisticsParams(metric="supply", groupby=["nope"])
    )

    assert result == {"error": "groupby: unknown grouper"}


@pytest.fixture(scope="module")
def solved_network() -> object:
    return solved(dispatch_network())


def _record(project, network) -> str:
    return add_record_network(project, "networks/grid.record", network)


def _viewer(db: Session):
    user = add_user(db)
    project = add_project(db, user)
    access: Access = editor_access(project, user, ProjectRole.VIEWER)
    return access, project


def test_service_returns_the_engine_table(engine_db: Session, solved_network) -> None:
    access, project = _viewer(engine_db)
    network = _record(project, solved_network)
    query = {"metric": "supply", "groupby_time": "none"}

    got = workdir_actions.project_statistics(access, [network], query).model_dump(
        mode="json"
    )

    expected = compute_statistics(
        StatisticsQuery(networks=[network], **query),
        [project_dir(project) / network],
    )
    assert got["metric"] == "supply"
    assert got["unit"] == expected.unit
    assert got["dimensions"] == list(expected.dimensions)
    assert got["columns"]["value"] == pytest.approx(expected.frame["value"].tolist())
    assert len(got["columns"]["value"]) > 0
    assert got["total_rows"] == len(expected.frame)


def test_service_sends_only_the_first_rows_and_the_full_count(
    engine_db: Session, solved_network, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert workdir_actions.AGENT_ROWS == STATISTICS_ROW_CAP == 200
    access, project = _viewer(engine_db)
    network = _record(project, solved_network)
    query = {"metric": "supply", "groupby_time": "none"}
    expected = compute_statistics(
        StatisticsQuery(networks=[network], **query),
        [project_dir(project) / network],
    )
    monkeypatch.setattr(workdir_actions, "AGENT_ROWS", 2)
    assert len(expected.frame) > 2

    got = workdir_actions.project_statistics(access, [network], query).model_dump(
        mode="json"
    )

    assert got["total_rows"] == len(expected.frame)
    assert all(len(column) == 2 for column in got["columns"].values())
    assert got["columns"]["value"] == pytest.approx(
        expected.frame["value"].tolist()[:2]
    )


def _refused(access, networks: list[str]) -> DomainError:
    with pytest.raises(DomainError) as refused:
        workdir_actions.project_statistics(access, networks, {"metric": "supply"})
    return refused.value


def test_service_refuses_a_list_with_another_projects_network(
    engine_db: Session, solved_network
) -> None:
    access, project = _viewer(engine_db)
    own = _record(project, solved_network)
    _record(add_project(engine_db, add_user(engine_db)), solved_network)

    refused = _refused(access, [own, "networks/other.record"])

    assert (refused.status_code, refused.detail) == (404, "Network not found")


def test_service_hides_a_network_whose_record_is_gone(engine_db: Session) -> None:
    access, _project = _viewer(engine_db)

    refused = _refused(access, ["networks/gone.record"])

    assert (refused.status_code, refused.detail) == (404, "Network not found")


def test_service_hides_another_projects_network(
    engine_db: Session, solved_network
) -> None:
    access, _project = _viewer(engine_db)
    _record(add_project(engine_db, add_user(engine_db)), solved_network)

    refused = _refused(access, ["networks/grid.record"])

    assert (refused.status_code, refused.detail) == (404, "Network not found")


async def test_tool_passes_groupby_false_and_drops_unset_options(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    route = _serve(monkeypatch, _table(1))

    await statistics_impl(
        deps,
        [NETWORK_ID],
        StatisticsParams(metric="installed_capacity", groupby=False, storage=True),
    )

    assert _sent(route) == {
        "networks": [NETWORK_ID],
        "query": {"metric": "installed_capacity", "groupby": False, "storage": True},
    }


async def test_tool_passes_drop_zero_false_and_a_window(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    route = _serve(monkeypatch, _table(1))
    params = StatisticsParams.model_validate(
        {
            "metric": "supply",
            "drop_zero": False,
            "window": {"start": "2013-01-01T00:00:00", "end": "2013-02-01T00:00:00"},
        }
    )

    await statistics_impl(deps, [NETWORK_ID], params)

    assert _sent(route) == {
        "networks": [NETWORK_ID],
        "query": {
            "metric": "supply",
            "drop_zero": False,
            "window": {"start": "2013-01-01T00:00:00", "end": "2013-02-01T00:00:00"},
        },
    }


async def test_tool_refusal_of_a_metric_option_comes_back_verbatim(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(
        monkeypatch,
        raises=DomainError("storage: is not an option of opex", status_code=422),
    )

    result = await statistics_impl(
        deps, [NETWORK_ID], StatisticsParams(metric="opex", storage=True)
    )

    assert result == {"error": "storage: is not an option of opex"}


def test_tool_schema_is_networks_plus_the_shared_params() -> None:
    tool = project_toolset.tools["statistics"]
    schema = tool.function_schema.json_schema
    assert set(schema["properties"]) == {"networks", "query"}
    query = schema["properties"]["query"]
    query = (
        schema["$defs"][query["$ref"].rsplit("/", 1)[1]] if "$ref" in query else query
    )
    assert set(query["properties"]) == set(StatisticsParams.model_fields)


def _without_titles(node: object) -> object:
    if isinstance(node, dict):
        return {k: _without_titles(v) for k, v in node.items() if k != "title"}
    if isinstance(node, list):
        return [_without_titles(v) for v in node]
    return node


def test_tool_query_schema_equals_the_statistics_source_query_schema() -> None:
    from pypsa_app.backend.services.charts.registry import source_infos

    schema = project_toolset.tools["statistics"].function_schema.json_schema
    defs = dict(schema["$defs"])
    tool_query = {**defs.pop("StatisticsParams"), "$defs": defs}
    source = next(i for i in source_infos() if i.name == "statistics")

    assert _without_titles(tool_query) == _without_titles(source.query_schema)
