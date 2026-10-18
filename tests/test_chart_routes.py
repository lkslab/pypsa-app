"""`GET /charts/sources` and `POST /charts/render`: the stateless chart surface."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from limits.aio.storage import MemoryStorage

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.api.routes.charts import router as charts_router
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.ratelimit import build_rate_limiter
from pypsa_app.backend.services.charts.directive import (
    directive_networks,
    parse_chart_directives,
)
from tests.helpers.networks import add_record_network, dispatch_network, solved
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    authenticate_as,
    bearer_identity,
    credential_headers,
)

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

_QUERY = {"metric": "optimal_capacity", "groupby": ["carrier"]}


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((charts_router, ""))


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
        "source": "statistics",
        "form": "stacked_bar",
        "query": _QUERY,
        "networks": networks,
        **extra,
    }


def test_sources_lists_the_six_with_forms(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/charts/sources")

    assert res.status_code == 200, res.text
    by_name = {s["name"]: s for s in res.json()}
    assert list(by_name) == [
        "statistics",
        "attribute",
        "sankey",
        "cost_treemap",
        "capacity_map",
        "conversion_graph",
    ]
    assert {f["name"] for f in by_name["statistics"]["forms"]} >= {"bar", "heatmap"}
    assert all(s["forms"] and s["query_schema"] for s in by_name.values())
    faceting = {f["name"] for s in by_name.values() for f in s["forms"] if f["facets"]}
    assert faceting == {"bar", "stacked_bar", "line", "area", "duration_curve"}
    assert not any(f["facets"] for f in by_name["sankey"]["forms"])
    assert not any(
        f["facets"] for f in by_name["statistics"]["forms"] if f["name"] == "heatmap"
    )


def test_a_viewer_gets_spec_lint_directive_and_names(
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
    assert body["definition"] == {
        "source": "statistics",
        "form": "stacked_bar",
        "query": _QUERY,
        "networks": [path],
        "facet": None,
    }
    assert body["lint"]["panels"] == 1
    assert body["spec"]["option"]["series"]
    assert body["lint"]["points"] > 0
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
    assert "unknown form 'pie'" in res.json()["detail"]


def test_an_unknown_source_lists_the_known_ones(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    res = TestClient(app).post(
        "/charts/render", json=_body(project, ["a.record"], source="nope")
    )

    assert res.status_code == 422, res.text
    assert "statistics" in res.json()["detail"]


def test_an_invalid_query_is_422(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    res = TestClient(app).post(
        "/charts/render", json=_body(project, ["a.record"], query={"metric": "x"})
    )

    assert res.status_code == 422, res.text


def test_the_routes_carry_the_scoped_credential_marker(app: FastAPI) -> None:
    paths = app.openapi()["paths"]

    assert paths["/charts/render"]["post"]["x-scoped-credential"] == "turn"
    assert paths["/charts/sources"]["get"]["x-scoped-credential"] == "turn"


def test_a_credential_for_another_project_is_refused_on_render(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch, solved_network
) -> None:
    bearer_identity(app, monkeypatch)
    owner = add_user(db)
    mine = add_project(db, owner)
    other = add_project(db, owner)
    path = _row(other, solved_network)

    res = TestClient(app).post(
        "/charts/render",
        json=_body(other, [path]),
        headers=credential_headers(owner, mine),
    )

    assert res.status_code == 404, res.text


def test_a_credential_for_the_project_renders(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch, solved_network
) -> None:
    bearer_identity(app, monkeypatch)
    owner = add_user(db)
    project = add_project(db, owner)
    path = _row(project, solved_network)
    headers = credential_headers(owner, project)
    client = TestClient(app)

    assert client.get("/charts/sources", headers=headers).status_code == 200
    res = client.post("/charts/render", json=_body(project, [path]), headers=headers)

    assert res.status_code == 200, res.text


def test_a_rate_limited_render_is_429(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module.settings, "ratelimit_expensive", "2/minute")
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
    assert len(body["spec"]["option"]["grid"]) == 2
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
        "/charts/render",
        json={
            "project_id": str(project.id),
            "source": "sankey",
            "networks": [path],
            "facet": "network",
        },
    )

    assert res.status_code == 422, res.text
    assert "draws no facets" in res.text


def test_render_chart_response_422s_an_unknown_form() -> None:
    from pypsa_app.backend.schemas.charts import ChartRenderRequest
    from pypsa_app.backend.services.charts.render import render_chart_response
    from pypsa_app.backend.services.charts.spec import ChartRenderError

    body = ChartRenderRequest(
        project_id=uuid.uuid4(),
        source="statistics",
        form="pie",
        query={"metric": "capex"},
        networks=["a.nc"],
    )
    with pytest.raises(ChartRenderError) as exc:
        render_chart_response(None, body)  # type: ignore[arg-type]
    assert exc.value.status_code == 422
