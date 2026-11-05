"""`POST /charts/render`: the stateless chart surface."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from limits.aio.storage import MemoryStorage

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.api.ratelimit import build_rate_limiter
from pypsa_app.backend.api.routes.charts import router as charts_router
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.directive import (
    directive_networks,
    parse_chart_directives,
)
from tests.support.networks import add_record_network, dispatch_network, solved
from tests.support.settings import settings_override
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    authenticate_as,
)

if TYPE_CHECKING:
    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session

_QUERY = {"metric": "optimal_capacity", "groupby": ["carrier"]}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((charts_router, ""),)


@pytest.fixture(scope="module")
def solved_network() -> object:
    return solved(dispatch_network())


def _row(project, network) -> str:
    return add_record_network(
        project, f"networks/{uuid.uuid4().hex[:8]}.record", network
    )


def _body(project, networks: list[str], **extra: object) -> dict:
    return {
        "project_id": str(project.id),
        "definition": {
            "source": "statistics",
            "form": "stacked_bar",
            "query": _QUERY,
            "networks": networks,
            **extra,
        },
    }


def test_the_sources_listing_is_gone(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    assert TestClient(app).get("/charts/sources").status_code == 404


def test_a_viewer_gets_data_lint_directive_and_names(
    app: FastAPI, db: Session, solved_network
) -> None:
    project = add_project(db, add_user(db))
    path = _row(project, solved_network)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).post("/charts/render", json=_body(project, [path]))

    assert res.status_code == 200, res.text
    body = res.json()
    definition = body["definition"]
    assert (definition["source"], definition["form"]) == ("statistics", "stacked_bar")
    assert definition["networks"] == [path]
    assert definition["facet"] is None
    # the canonical definition carries the query's defaults
    assert definition["query"]["metric"] == "optimal_capacity"
    assert definition["query"]["groupby"] == ["carrier"]
    assert definition["query"]["drop_zero"] is True
    assert body["lint"]["panels"] == 1
    assert body["data"]["kind"] == "table"
    assert body["data"]["columns"] == ["carrier", "value"]
    assert body["data"]["encoding"]["x"] == "carrier"
    assert body["lint"]["points"] == len(body["data"]["rows"]) > 0
    assert body["unit"]
    assert "spec" not in body
    assert body["title"] == "Optimal capacity"
    assert [n["id"] for n in body["networks"]] == [path]
    assert body["networks"][0]["name"]
    [parsed] = parse_chart_directives(body["directive"])
    assert parsed.attrs["source"] == "statistics"
    assert parsed.attrs["form"] == "stacked_bar"
    assert directive_networks(parsed.attrs) == [path]


def test_a_non_member_gets_404(app: FastAPI, db: Session, solved_network) -> None:
    project = add_project(db, add_user(db))
    path = _row(project, solved_network)
    authenticate_as(app, add_user(db))

    res = TestClient(app).post("/charts/render", json=_body(project, [path]))

    assert res.status_code == 404, res.text


def test_a_missing_network_is_404_naming_it(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    res = TestClient(app).post(
        "/charts/render", json=_body(project, ["networks/gone.record"])
    )

    assert res.status_code == 404, res.text
    assert "networks/gone.record" in res.json()["detail"]


def test_a_bad_form_is_422(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    res = TestClient(app).post(
        "/charts/render", json=_body(project, ["a.record"], form="pie")
    )

    assert res.status_code == 422, res.text
    [error] = res.json()["detail"]
    assert error["loc"] == ["body", "definition", "statistics", "form"]
    assert error["input"] == "pie"
    for form in ("bar", "stacked_bar", "heatmap"):
        assert form in error["msg"]


def test_an_unknown_source_lists_the_known_ones(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    res = TestClient(app).post(
        "/charts/render", json=_body(project, ["a.record"], source="nope")
    )

    assert res.status_code == 422, res.text
    [error] = res.json()["detail"]
    assert error["loc"] == ["body", "definition"]
    for source in ("statistics", "attribute", "sankey", "conversion_graph"):
        assert source in error["msg"]


def test_an_invalid_query_is_422(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    res = TestClient(app).post(
        "/charts/render", json=_body(project, ["a.record"], query={"metric": "x"})
    )

    assert res.status_code == 422, res.text


def test_a_rate_limited_render_is_429(app: FastAPI, db: Session) -> None:
    settings_override(mode="server", ratelimit_expensive="2/minute")
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings, storage=MemoryStorage()
    )
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    client = TestClient(app)

    codes = [
        client.post(
            "/charts/render", json=_body(project, ["networks/x.record"])
        ).status_code
        for _ in range(3)
    ]

    assert codes == [404, 404, 429], codes


def test_a_facet_returns_two_panels_the_lint_and_the_directive(
    app: FastAPI, db: Session, solved_network
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    first, second = _row(project, solved_network), _row(project, solved_network)
    authenticate_as(app, owner)

    res = TestClient(app).post(
        "/charts/render", json=_body(project, [first, second], facet="network")
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["definition"]["facet"] == "network"
    assert body["data"]["encoding"]["facet"] == "network"
    assert body["data"]["columns"] == ["network", "carrier", "value"]
    assert body["lint"]["facet"] == "network"
    assert body["lint"]["panels"] == 2
    assert body["title"] == "Optimal capacity by network"
    [parsed] = parse_chart_directives(body["directive"])
    assert parsed.attrs["facet"] == "network"


def test_a_facet_on_a_non_faceting_form_is_422(
    app: FastAPI, db: Session, solved_network
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    path = _row(project, solved_network)
    authenticate_as(app, owner)

    res = TestClient(app).post(
        "/charts/render", json=_body(project, [path], form="heatmap", facet="network")
    )

    assert res.status_code == 422, res.text
    assert "draws no facets" in res.text


def test_a_facet_on_a_special_is_an_unknown_field(
    app: FastAPI, db: Session, solved_network
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    path = _row(project, solved_network)
    authenticate_as(app, owner)

    res = TestClient(app).post(
        "/charts/render",
        json={
            "project_id": str(project.id),
            "definition": {"source": "sankey", "networks": [path], "facet": "network"},
        },
    )

    assert res.status_code == 422, res.text
    assert "facet" in res.text
    assert "Extra inputs are not permitted" in res.text


def test_render_chart_response_422s_a_facet_on_a_heatmap() -> None:
    from pypsa_app.backend.errors import UnprocessableError
    from pypsa_app.backend.schemas.charts import StatisticsChart
    from pypsa_app.backend.services.charts.render import render_chart_response
    from recordstats import StatisticsParams

    definition = StatisticsChart(
        source="statistics",
        form="heatmap",
        query=StatisticsParams(metric="prices"),
        networks=["a.nc"],
        facet="carrier",
    )
    with pytest.raises(UnprocessableError) as exc:
        render_chart_response(None, definition)  # type: ignore[arg-type]
    assert exc.value.status_code == 422
    assert "draws no facets" in exc.value.detail
