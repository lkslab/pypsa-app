"""The chart store, render cache, directive and the routes over them."""

from __future__ import annotations

import shutil
import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.backchannel_deps import TurnContext, get_turn_context
from pypsa_app.backend.api.routes.agent.backchannel.charts import (
    router as backchannel_router,
)
from pypsa_app.backend.api.routes.charts import router as charts_router
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Chart, ProjectRole
from pypsa_app.backend.policy import Access
from pypsa_app.backend.services.charts import render as render_module
from pypsa_app.backend.services.charts import store as store_module
from pypsa_app.backend.services.charts.cache import cache_key
from pypsa_app.backend.services.charts.directive import (
    chart_directive,
    parse_chart_directives,
)
from pypsa_app.backend.services.charts.registry import UnknownRecipeError
from pypsa_app.backend.services.charts.render import render_chart
from pypsa_app.backend.services.charts.spec import ENGINE_SALT, ChartRenderError
from pypsa_app.backend.services.charts.store import (
    create_chart,
    get_chart,
    list_charts,
)
from tests.helpers.networks import add_recorded_network, dispatch_network, solved
from tests.helpers.users import add_member, add_project, add_user, authenticate_as

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from sqlalchemy.orm import Session

BAR = {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"}


@pytest.fixture(scope="module")
def solved_network() -> object:
    return solved(dispatch_network())


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (charts_router, "/api/v1"), (backchannel_router, "/api/v1/agent")
    )


# --- cache key -------------------------------------------------------------


def test_cache_key_ignores_dict_key_order(tmp_path: Path) -> None:
    a = cache_key("r", {"a": 1, "b": 2}, [tmp_path])
    b = cache_key("r", {"b": 2, "a": 1}, [tmp_path])
    assert a == b


def test_cache_key_follows_params_recipe_and_path_order(tmp_path: Path) -> None:
    one, two = tmp_path / "1", tmp_path / "2"
    base = cache_key("r", {"a": 1}, [one, two])
    assert base != cache_key("r", {"a": 2}, [one, two])
    assert base != cache_key("s", {"a": 1}, [one, two])
    assert base != cache_key("r", {"a": 1}, [two, one])


def test_cache_key_changes_with_engine_salt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = cache_key("r", {}, [tmp_path])
    monkeypatch.setattr(
        "pypsa_app.backend.services.charts.cache.ENGINE_SALT", ENGINE_SALT + "x"
    )
    assert cache_key("r", {}, [tmp_path]) != before


# --- directive -------------------------------------------------------------


def test_directive_round_trips_and_parses_inside_a_row() -> None:
    first, second = uuid.uuid4(), uuid.uuid4()
    body = (
        f"text\n{chart_directive(first)}\n:::row\n"
        f"{chart_directive(second)}\n:::\n"
        f"inline {chart_directive(first)} not anchored\n"
    )
    assert chart_directive(first) == f'::chart{{id="{first.hex}"}}'
    assert [cid for _, cid in parse_chart_directives(body)] == [first.hex, second.hex]


# --- store -----------------------------------------------------------------


def _project_with_network(db: Session, tmp_path: Path, network):
    user = add_user(db)
    project = add_project(db, user)
    return user, project, add_recorded_network(db, project, tmp_path, network)


def test_create_stores_the_call_and_lints_a_generic_chart(
    db: Session, tmp_path: Path, solved_network
) -> None:
    user, project, net = _project_with_network(db, tmp_path, solved_network)

    created = create_chart(
        db,
        project,
        recipe="statistics",
        network_ids=[str(net.id)],
        params=BAR,
        user=user,
    )

    chart = created.chart
    assert chart.network_ids == [str(net.id)]
    assert chart.params["kind"] == "bar"
    assert chart.meta["title"] == "Installed capacity"
    assert chart.created_by == user.id
    assert created.lint is not None
    assert created.lint.x == "carrier"
    assert created.lint.series is None
    assert created.lint.points > 0
    assert created.lint.unit == "MW"
    assert get_chart(db, chart.id).id == chart.id
    assert [c.id for c in list_charts(db, project.id)] == [chart.id]


def test_create_refuses_unknown_recipe_and_bad_params(
    db: Session, tmp_path: Path, solved_network
) -> None:
    user, project, net = _project_with_network(db, tmp_path, solved_network)
    with pytest.raises(UnknownRecipeError):
        create_chart(
            db, project, recipe="nope", network_ids=[str(net.id)], params={}, user=user
        )
    with pytest.raises(ChartRenderError, match="invalid params"):
        create_chart(
            db,
            project,
            recipe="statistics",
            network_ids=[str(net.id)],
            params={"metric": "installed_capacity"},
            user=user,
        )
    assert list_charts(db, project.id) == []


def test_create_refuses_a_foreign_project_network(
    db: Session, tmp_path: Path, solved_network
) -> None:
    user, project, _ = _project_with_network(db, tmp_path, solved_network)
    other = add_project(db, user, name="other")
    foreign = add_recorded_network(db, other, tmp_path, solved_network)
    with pytest.raises(NotFoundError):
        create_chart(
            db,
            project,
            recipe="statistics",
            network_ids=[str(foreign.id)],
            params=BAR,
            user=user,
        )


def test_create_refuses_an_encoding_failure_with_its_detail(
    db: Session, tmp_path: Path, solved_network
) -> None:
    user, project, net = _project_with_network(db, tmp_path, solved_network)
    with pytest.raises(ChartRenderError, match="beyond the two a chart draws"):
        create_chart(
            db,
            project,
            recipe="statistics",
            network_ids=[str(net.id)],
            params={
                "metric": "installed_capacity",
                "groupby": ["carrier", "bus", "bus_carrier"],
                "kind": "bar",
            },
            user=user,
        )
    assert list_charts(db, project.id) == []


def test_a_handcrafted_recipe_stores_without_rendering(
    db: Session, tmp_path: Path, solved_network, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, project, net = _project_with_network(db, tmp_path, solved_network)

    def boom(*_a: object, **_k: object) -> None:
        raise AssertionError("rendered")

    monkeypatch.setattr(store_module, "render_cached", boom)
    created = create_chart(
        db,
        project,
        recipe="attribute",
        network_ids=[str(net.id)],
        params={"component": "Generator", "attribute": "p_nom"},
        user=user,
    )
    assert created.lint is None
    assert created.chart.recipe == "attribute"


def test_create_enforces_recipe_limits_without_a_render(
    db: Session, tmp_path: Path, solved_network
) -> None:
    user, project, net = _project_with_network(db, tmp_path, solved_network)
    second = add_recorded_network(db, project, tmp_path, solved_network)
    attr = {"component": "Generator", "attribute": "p_nom"}

    def create(ids: list[str]) -> None:
        create_chart(
            db, project, recipe="attribute", network_ids=ids, params=attr, user=user
        )

    with pytest.raises(ChartRenderError, match="at most 1"):
        create([str(net.id), str(second.id)])
    with pytest.raises(ChartRenderError, match="duplicate"):
        create_chart(
            db,
            project,
            recipe="statistics",
            network_ids=[str(net.id), net.id.hex.upper()],
            params=BAR,
            user=user,
        )
    shutil.rmtree(net.record_path)
    with pytest.raises(NotFoundError):
        create([str(net.id)])
    assert list_charts(db, project.id) == []


def test_create_caches_canonical_network_ids(
    db: Session, tmp_path: Path, solved_network
) -> None:
    user, project, net = _project_with_network(db, tmp_path, solved_network)
    created = create_chart(
        db,
        project,
        recipe="statistics",
        network_ids=[net.id.hex.upper()],
        params=BAR,
        user=user,
    )
    assert created.chart.network_ids == [str(net.id)]
    spec = render_chart(db, created.chart).spec
    assert net.id.hex.upper() not in str(spec.model_dump())


# --- render ----------------------------------------------------------------


def _chart(db: Session, tmp_path: Path, network):
    user, project, net = _project_with_network(db, tmp_path, network)
    created = create_chart(
        db,
        project,
        recipe="statistics",
        network_ids=[str(net.id)],
        params=BAR,
        user=user,
    )
    return user, project, net, created.chart


def test_render_resolves_names_after_the_cache(
    db: Session, tmp_path: Path, solved_network
) -> None:
    _, _, net, chart = _chart(db, tmp_path, solved_network)
    first = render_chart(db, chart)
    net.name = "renamed"
    db.commit()
    second = render_chart(db, chart)
    assert first.spec == second.spec
    assert second.networks == [{"id": net.id, "name": "renamed"}]


def test_render_404_names_a_deleted_network(
    db: Session, tmp_path: Path, solved_network
) -> None:
    _, _, net, chart = _chart(db, tmp_path, solved_network)
    gone = str(net.id)
    db.delete(net)
    db.commit()
    with pytest.raises(NotFoundError, match=f"Network {gone} of this chart not found"):
        render_chart(db, chart)


def test_a_cache_hit_does_not_recompute(
    db: Session, tmp_path: Path, solved_network, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, _, chart = _chart(db, tmp_path, solved_network)
    render_chart(db, chart)

    def boom(*_a: object, **_k: object) -> None:
        raise AssertionError("recomputed")

    monkeypatch.setattr(render_module, "render_recipe", boom)
    render_chart(db, chart)


# --- routes ----------------------------------------------------------------


def test_get_chart_route_is_404_for_a_non_member(
    app: FastAPI, db: Session, tmp_path: Path, solved_network
) -> None:
    _, _, _, chart = _chart(db, tmp_path, solved_network)
    stranger = add_user(db)
    authenticate_as(app, stranger)
    assert TestClient(app).get(f"/api/v1/charts/{chart.id}").status_code == 404


def test_get_chart_route_serves_the_spec_to_a_viewer(
    app: FastAPI, db: Session, tmp_path: Path, solved_network
) -> None:
    _, project, net, chart = _chart(db, tmp_path, solved_network)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).get(f"/api/v1/charts/{chart.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["recipe"] == "statistics"
    assert body["networks"] == [{"id": str(net.id), "name": net.name}]
    assert body["spec"]["recipe"] == "statistics"
    assert body["meta"]["title"] == "Installed capacity"


def test_get_chart_route_404_when_unknown(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))
    assert TestClient(app).get(f"/api/v1/charts/{uuid.uuid4()}").status_code == 404


def test_recipes_route_lists_every_recipe(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))
    res = TestClient(app).get("/api/v1/charts/recipes")
    assert res.status_code == 200
    assert {"statistics", "attribute"} <= {r["name"] for r in res.json()}


def test_project_routes_create_list_and_gate_on_editor(
    app: FastAPI, db: Session, tmp_path: Path, solved_network
) -> None:
    owner, project, net = _project_with_network(db, tmp_path, solved_network)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    body = {"recipe": "statistics", "networks": [str(net.id)], "params": BAR}

    authenticate_as(app, viewer)
    assert (
        TestClient(app)
        .post(f"/api/v1/projects/{project.id}/charts", json=body)
        .status_code
        == 403
    )

    authenticate_as(app, owner)
    created = TestClient(app).post(f"/api/v1/projects/{project.id}/charts", json=body)
    assert created.status_code == 201
    listed = TestClient(app).get(f"/api/v1/projects/{project.id}/charts").json()
    assert [c["id"] for c in listed] == [created.json()["id"]]

    refused = TestClient(app).post(
        f"/api/v1/projects/{project.id}/charts", json={**body, "recipe": "nope"}
    )
    assert refused.status_code == 422


def test_backchannel_creates_a_chart_and_returns_the_directive(
    app: FastAPI, db: Session, tmp_path: Path, solved_network
) -> None:
    user, project, net = _project_with_network(db, tmp_path, solved_network)
    app.dependency_overrides[get_turn_context] = lambda: TurnContext(
        user, None, project, Access(role=ProjectRole.EDITOR)
    )

    res = TestClient(app).post(
        "/api/v1/agent/charts",
        json={"recipe": "statistics", "networks": [str(net.id)], "params": BAR},
    )

    assert res.status_code == 201
    out = res.json()
    assert out["directive"] == f'::chart{{id="{uuid.UUID(out["chart_id"]).hex}"}}'
    assert out["title"] == "Installed capacity"
    assert out["lint"]["x"] == "carrier"
    assert db.get(Chart, uuid.UUID(out["chart_id"])) is not None
    recipes = TestClient(app).get("/api/v1/agent/charts/recipes")
    assert recipes.status_code == 200


def test_backchannel_recipes_refuse_a_caller_without_a_credential(
    app: FastAPI,
) -> None:
    assert TestClient(app).get("/api/v1/agent/charts/recipes").status_code == 401
