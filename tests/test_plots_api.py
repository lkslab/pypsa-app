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
from pypsa_app.backend.models import Network, ProjectRole
from pypsa_app.backend.services.record import write_network_record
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
        fields = {field["name"]: field for field in kind["params"]}
        # `attribute` is component-agnostic and carries no `bus_carrier` -
        # every bus-scoped kind still must.
        if "bus_carrier" in fields:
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
