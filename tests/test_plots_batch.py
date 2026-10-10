"""`POST /plots/batch` and the render cache it shares with `POST /plots/render`.

Fault isolation and the duplicate/size guard rails live here; parity of the
render itself is covered by the single-render and per-kind test files. The
cache-hit test is the important one: it proves a hit never touches the
record by deleting it out from under a second identical render.
"""

from __future__ import annotations

import shutil
import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.plots import router as plots_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.models import Network, ProjectRole
from pypsa_app.backend.services.plots.cache import _get_plot_lru
from tests.helpers.networks import add_network, sited_network
from tests.helpers.users import add_member, add_project, add_user, authenticate_as

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((plots_router, "/plots"))


@pytest.fixture(autouse=True)
def _clear_plot_lru() -> None:
    """Each test gets a clean in-process LRU singleton, so hits/misses are
    deterministic (record paths are unique per test anyway, but this keeps
    the LRU's size bound from ever mattering to the suite)."""
    _get_plot_lru.cache_clear()
    return


def _without_directive(body: dict) -> dict:
    """A single render's body minus `directive`, which batch items do not carry."""
    return {k: v for k, v in body.items() if k != "directive"}


def _write_network(db: Session, tmp_path: Path) -> Network:
    project = add_project(db, add_user(db))
    record_path = tmp_path / "records" / uuid.uuid4().hex
    record_path.parent.mkdir(parents=True, exist_ok=True)
    write_network_record(sited_network(), record_path)
    return add_network(db, project, record_path=str(record_path))


def _viewer_network(db: Session, tmp_path: Path) -> tuple[Network, object]:
    user = add_user(db)
    network = _write_network(db, tmp_path)
    add_member(db, network.project, user, ProjectRole.VIEWER)
    return network, user


# --- cache -------------------------------------------------------------


def test_a_second_identical_render_hits_the_cache_and_skips_the_record(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    network, user = _viewer_network(db, tmp_path)
    authenticate_as(app, user)
    client = TestClient(app)
    body = {"kind": "installed_capacity", "network_id": str(network.id)}

    first = client.post("/plots/render", json=body)
    assert first.status_code == 200, first.text

    with new_session() as session:
        row = session.get(Network, network.id)
        shutil.rmtree(row.record_path)

    second = client.post("/plots/render", json=body)

    assert second.status_code == 200, second.text
    assert second.json() == first.json()


def test_empty_params_and_explicit_defaults_share_one_cache_entry(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    network, user = _viewer_network(db, tmp_path)
    authenticate_as(app, user)
    client = TestClient(app)

    first = client.post(
        "/plots/render",
        json={"kind": "installed_capacity", "network_id": str(network.id)},
    )
    assert first.status_code == 200, first.text

    with new_session() as session:
        row = session.get(Network, network.id)
        shutil.rmtree(row.record_path)

    second = client.post(
        "/plots/render",
        json={
            "kind": "installed_capacity",
            "network_id": str(network.id),
            "params": first.json()["params"],
        },
    )

    assert second.status_code == 200, second.text
    assert second.json() == first.json()


def test_bad_params_still_422_before_any_cache_lookup(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    network, user = _viewer_network(db, tmp_path)
    authenticate_as(app, user)
    client = TestClient(app)

    res = client.post(
        "/plots/render",
        json={
            "kind": "installed_capacity",
            "network_id": str(network.id),
            "params": {"group_by": "nonsense"},
        },
    )

    assert res.status_code == 422, res.text


# --- batch ---------------------------------------------------------------


def test_batch_of_one_is_byte_identical_to_the_single_render(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    network, user = _viewer_network(db, tmp_path)
    authenticate_as(app, user)
    client = TestClient(app)
    spec = {"kind": "installed_capacity", "network_id": str(network.id)}

    single = client.post("/plots/render", json=spec)
    assert single.status_code == 200, single.text

    batch = client.post("/plots/batch", json={"specs": [{"key": "a", **spec}]})

    assert batch.status_code == 200, batch.text
    assert batch.json()["results"]["a"]["ok"] == _without_directive(single.json())


def test_batch_runs_every_spec_and_matches_individual_renders(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    network, user = _viewer_network(db, tmp_path)
    authenticate_as(app, user)
    client = TestClient(app)

    specs = [
        {"key": "cap", "kind": "installed_capacity", "network_id": str(network.id)},
        {"key": "trans", "kind": "transmission", "network_id": str(network.id)},
    ]

    batch = client.post("/plots/batch", json={"specs": specs})
    assert batch.status_code == 200, batch.text
    results = batch.json()["results"]

    for spec in specs:
        single = client.post(
            "/plots/render",
            json={"kind": spec["kind"], "network_id": spec["network_id"]},
        )
        assert single.status_code == 200, single.text
        assert results[spec["key"]]["ok"] == _without_directive(single.json())
        assert results[spec["key"]]["error"] is None


def test_batch_isolates_an_unknown_kind_and_an_unseen_network(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    network, user = _viewer_network(db, tmp_path)
    authenticate_as(app, user)
    client = TestClient(app)

    specs = [
        {"key": "good", "kind": "installed_capacity", "network_id": str(network.id)},
        {"key": "bad_kind", "kind": "no_such_kind", "network_id": str(network.id)},
        {
            "key": "bad_network",
            "kind": "installed_capacity",
            "network_id": str(uuid.uuid4()),
        },
    ]

    res = client.post("/plots/batch", json={"specs": specs})

    assert res.status_code == 200, res.text
    results = res.json()["results"]
    assert results["good"]["ok"] is not None
    assert results["good"]["error"] is None
    assert results["bad_kind"]["ok"] is None
    assert results["bad_kind"]["error"]["status"] == 404
    assert results["bad_network"]["ok"] is None
    assert results["bad_network"]["error"]["status"] == 404


def test_batch_over_thirty_specs_is_422(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    network, user = _viewer_network(db, tmp_path)
    authenticate_as(app, user)
    client = TestClient(app)

    specs = [
        {"key": f"s{i}", "kind": "installed_capacity", "network_id": str(network.id)}
        for i in range(31)
    ]

    res = client.post("/plots/batch", json={"specs": specs})

    assert res.status_code == 422, res.text


def test_batch_empty_specs_is_422(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))
    res = TestClient(app).post("/plots/batch", json={"specs": []})
    assert res.status_code == 422, res.text


def test_batch_duplicate_keys_are_422(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    network, user = _viewer_network(db, tmp_path)
    authenticate_as(app, user)
    client = TestClient(app)

    specs = [
        {"key": "dup", "kind": "installed_capacity", "network_id": str(network.id)},
        {"key": "dup", "kind": "capex", "network_id": str(network.id)},
    ]

    res = client.post("/plots/batch", json={"specs": specs})

    assert res.status_code == 422, res.text
