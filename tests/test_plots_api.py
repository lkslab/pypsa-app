"""`GET /plots/kinds` and `POST /plots/render`, the registry's two HTTP routes.

Authorization follows the network's project role exactly like the map
routes (`tests/test_map_metrics.py`, `tests/test_network_routes.py`): missing
and refused both read as 404. The render behavior itself (parity against
`n.statistics`) lives in `tests/test_plots_capacity.py`; this file is the
discovery payload plus the route's own guard rails - unknown kind, bad
params, network access, and the `needs_results` gate.
"""

from __future__ import annotations

import shutil
import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.plots import router as plots_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import Network, ProjectRole
from pypsa_app.backend.services.record import write_network_record
from pypsa_app.backend.settings import API_V1_PREFIX, Settings
from tests.helpers.networks import add_network, sited_network
from tests.helpers.users import add_member, add_project, add_user, authenticate_as

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((plots_router, "/plots"))


def _write_network(db: Session, tmp_path: Path) -> Network:
    """A network row, owned by a fresh throwaway project, backed by a real
    (unsolved) `sited_network()` record."""
    project = add_project(db, add_user(db))
    record_path = tmp_path / "records" / uuid.uuid4().hex
    record_path.parent.mkdir(parents=True, exist_ok=True)
    write_network_record(sited_network(), record_path)
    return add_network(db, project, record_path=str(record_path))


# --- discovery ---------------------------------------------------------------


def test_discovery_lists_every_registered_kind(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/plots/kinds")

    assert res.status_code == 200, res.text
    names = {kind["name"] for kind in res.json()["kinds"]}
    assert names == {
        "installed_capacity",
        "optimal_capacity",
        "expanded_capacity",
        "capex",
        "energy_balance",
        "transmission",
        "marginal_price",
        "attribute",
    }


def test_discovery_params_include_a_chart_field_with_choices(
    app: FastAPI, db: Session
) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/plots/kinds")

    for kind in res.json()["kinds"]:
        fields = {field["name"]: field for field in kind["params"]}
        assert fields["chart"]["role"] == "chart"
        assert fields["chart"]["type"] == "enum"
        assert set(fields["chart"]["choices"]) == set(kind["chart_types"])


def test_discovery_bus_carrier_param_carries_its_role(
    app: FastAPI, db: Session
) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/plots/kinds")

    for kind in res.json()["kinds"]:
        if kind["name"] == "attribute":
            # Component-agnostic, not bus-scoped - carries no `bus_carrier`.
            continue
        fields = {field["name"]: field for field in kind["params"]}
        assert fields["bus_carrier"]["role"] == "bus_carrier"


# --- render guard rails --------------------------------------------------


def test_unknown_kind_is_404(app: FastAPI, db: Session, tmp_path: Path) -> None:
    user = add_user(db)
    network = _write_network(db, tmp_path)
    authenticate_as(app, user)
    add_member(db, network.project, user, ProjectRole.VIEWER)

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": "no_such_kind", "network_id": str(network.id)},
    )

    assert res.status_code == 404, res.text


def test_unknown_param_name_is_422(app: FastAPI, db: Session, tmp_path: Path) -> None:
    user = add_user(db)
    network = _write_network(db, tmp_path)
    authenticate_as(app, user)
    add_member(db, network.project, user, ProjectRole.VIEWER)

    res = TestClient(app).post(
        "/plots/render",
        json={
            "kind": "installed_capacity",
            "network_id": str(network.id),
            "params": {"bogus_field": 1},
        },
    )

    assert res.status_code == 422, res.text


def test_bad_enum_value_is_422(app: FastAPI, db: Session, tmp_path: Path) -> None:
    user = add_user(db)
    network = _write_network(db, tmp_path)
    authenticate_as(app, user)
    add_member(db, network.project, user, ProjectRole.VIEWER)

    res = TestClient(app).post(
        "/plots/render",
        json={
            "kind": "installed_capacity",
            "network_id": str(network.id),
            "params": {"group_by": "nonsense"},
        },
    )

    assert res.status_code == 422, res.text


def test_unknown_network_id_is_404(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": "installed_capacity", "network_id": str(uuid.uuid4())},
    )

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network not found"


def test_a_network_in_a_project_the_user_has_no_role_on_is_404(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    network = _write_network(db, tmp_path)
    stranger = add_user(db)
    authenticate_as(app, stranger)

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": "installed_capacity", "network_id": str(network.id)},
    )

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network not found"


def test_a_deleted_record_dir_is_404(app: FastAPI, db: Session, tmp_path: Path) -> None:
    user = add_user(db)
    network = _write_network(db, tmp_path)
    add_member(db, network.project, user, ProjectRole.VIEWER)
    authenticate_as(app, user)

    with new_session() as session:
        row = session.get(Network, network.id)
        shutil.rmtree(row.record_path)

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": "installed_capacity", "network_id": str(network.id)},
    )

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network record not found"


def test_optimal_capacity_on_an_unsolved_record_is_422(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = add_user(db)
    network = _write_network(db, tmp_path)
    add_member(db, network.project, user, ProjectRole.VIEWER)
    authenticate_as(app, user)

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": "optimal_capacity", "network_id": str(network.id)},
    )

    assert res.status_code == 422, res.text
    assert res.json()["detail"] == "The network has no optimization results"


def test_installed_capacity_on_an_unsolved_record_succeeds(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = add_user(db)
    network = _write_network(db, tmp_path)
    add_member(db, network.project, user, ProjectRole.VIEWER)
    authenticate_as(app, user)

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": "installed_capacity", "network_id": str(network.id)},
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["kind"] == "installed_capacity"
    assert body["frame"]["columns"] == ["group", "value"]
    assert "title" not in body["option"]


# --- a bad driving field must not also fault the chart cross-check -----------


@pytest.mark.parametrize(
    ("kind", "params"),
    [
        ("energy_balance", {"per": "not-a-real-per"}),
        ("transmission", {"value": "not-a-real-value"}),
        (
            "attribute",
            {"component": "Generator", "source": "p_nom", "over": "sideways"},
        ),
    ],
    ids=["energy_balance:per", "transmission:value", "attribute:over"],
)
def test_a_bad_driving_field_reports_only_its_own_error_not_chart_too(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    kind: str,
    params: dict[str, str],
) -> None:
    """A1: the `chart` field's cross-check reads its driving field
    (`per`/`value`/`over`) off `info.data`. When that field itself fails
    validation, `info.data` never carries a key for it - the buggy version
    fell back to a guessed default there and then judged whatever `chart`
    happened to be against it, piling a spurious `chart` complaint onto the
    real one (`{"per": "foo"}` used to 422 with "chart, per" instead of just
    "per").
    """
    user = add_user(db)
    network = _write_network(db, tmp_path)
    add_member(db, network.project, user, ProjectRole.VIEWER)
    authenticate_as(app, user)

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": kind, "network_id": str(network.id), "params": params},
    )

    assert res.status_code == 422, res.text
    detail = res.json()["detail"]
    assert "chart" not in detail, detail


# --- the phase-1 statistics surface never quietly reappears -------------------


def test_the_old_statistics_endpoint_stays_gone() -> None:
    """A7: `/statistics` was deleted wholesale for the plot registry.

    The real app's own SPA fallback (`main._add_spa_routes`) is a GET-only
    catch-all route matching every path, so a POST to an unmounted `api/`
    path 405s (path-matched, method-mismatched) rather than 404 - a plain
    status check on POST alone would not actually pin "no such route". The
    `openapi()` path list is the direct check: it lists every route FastAPI
    actually dispatches to, so a re-added statistics router shows up there
    immediately, regardless of HTTP verb. A GET confirms the same from the
    HTTP side, hitting the catch-all's own explicit 404 for an `api/`-prefixed
    path with nothing behind it.
    """
    app = create_app(Settings())

    assert not any(
        path.startswith(f"{API_V1_PREFIX}/statistics")
        for path in app.openapi()["paths"]
    )

    res = TestClient(app).get(f"{API_V1_PREFIX}/statistics/")
    assert res.status_code == 404, res.text
