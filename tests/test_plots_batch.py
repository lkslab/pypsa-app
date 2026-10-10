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
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.services.plots import service as plots_service
from pypsa_app.backend.services.plots.cache import _get_plot_lru
from tests.helpers.networks import (
    RecordedNetwork,
    add_project_record,
    add_record_network,
    sited_network,
)
from tests.helpers.users import add_member, add_user, authenticate_as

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


def _write_network(db: Session, tmp_path: Path) -> RecordedNetwork:
    del tmp_path
    return add_project_record(db, add_user(db), sited_network())


def _viewer_network(db: Session, tmp_path: Path) -> tuple[RecordedNetwork, object]:
    user = add_user(db)
    network = _write_network(db, tmp_path)
    add_member(db, network.project, user, ProjectRole.VIEWER)
    return network, user


def _batch(network: RecordedNetwork, specs: list[dict]) -> dict:
    """A batch body over `network`'s project; each spec names the network by path."""
    return {
        "project_id": str(network.project_id),
        "specs": [{"network": network.path, **spec} for spec in specs],
    }


# --- cache -------------------------------------------------------------


def _forbid_record_queries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make any render that reaches the record's SQL door fail the test."""

    def _boom(*_args: object, **_kwargs: object) -> None:
        msg = "a cache hit must not open the record"
        raise AssertionError(msg)

    monkeypatch.setattr(plots_service, "record_sql", _boom)


def test_a_second_identical_render_hits_the_cache_and_skips_the_record(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    network, user = _viewer_network(db, tmp_path)
    authenticate_as(app, user)
    client = TestClient(app)
    body = {"kind": "installed_capacity", **network.ref}

    first = client.post("/plots/render", json=body)
    assert first.status_code == 200, first.text

    _forbid_record_queries(monkeypatch)
    second = client.post("/plots/render", json=body)

    assert second.status_code == 200, second.text
    assert second.json() == first.json()


def test_empty_params_and_explicit_defaults_share_one_cache_entry(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    network, user = _viewer_network(db, tmp_path)
    authenticate_as(app, user)
    client = TestClient(app)

    first = client.post(
        "/plots/render",
        json={"kind": "installed_capacity", **network.ref},
    )
    assert first.status_code == 200, first.text

    _forbid_record_queries(monkeypatch)
    second = client.post(
        "/plots/render",
        json={
            "kind": "installed_capacity",
            **network.ref,
            "params": first.json()["params"],
        },
    )

    assert second.status_code == 200, second.text
    assert second.json() == first.json()


def test_a_reconverted_record_busts_the_cache(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    network, user = _viewer_network(db, tmp_path)
    authenticate_as(app, user)
    client = TestClient(app)
    body = {"kind": "installed_capacity", **network.ref}
    first = client.post("/plots/render", json=body)
    assert first.status_code == 200, first.text

    grown = sited_network()
    grown.add("Generator", "wind3", bus="a0", carrier="wind", p_nom=100.0)
    shutil.rmtree(network.record_dir)
    add_record_network(network.project, network.path, grown)
    second = client.post("/plots/render", json=body)

    assert second.status_code == 200, second.text
    assert second.json()["frame"] != first.json()["frame"]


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
            **network.ref,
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
    spec = {"kind": "installed_capacity"}

    single = client.post("/plots/render", json={**spec, **network.ref})
    assert single.status_code == 200, single.text

    batch = client.post("/plots/batch", json=_batch(network, [{"key": "a", **spec}]))

    assert batch.status_code == 200, batch.text
    assert batch.json()["results"]["a"]["ok"] == _without_directive(single.json())


def test_batch_runs_every_spec_and_matches_individual_renders(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    network, user = _viewer_network(db, tmp_path)
    authenticate_as(app, user)
    client = TestClient(app)

    specs = [
        {"key": "cap", "kind": "installed_capacity"},
        {"key": "trans", "kind": "transmission"},
    ]

    batch = client.post("/plots/batch", json=_batch(network, specs))
    assert batch.status_code == 200, batch.text
    results = batch.json()["results"]

    for spec in specs:
        single = client.post(
            "/plots/render",
            json={"kind": spec["kind"], **network.ref},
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
        {"key": "good", "kind": "installed_capacity"},
        {"key": "bad_kind", "kind": "no_such_kind"},
        {
            "key": "bad_network",
            "kind": "installed_capacity",
            "network": "networks/none.record",
        },
    ]

    res = client.post("/plots/batch", json=_batch(network, specs))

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

    specs = [{"key": f"s{i}", "kind": "installed_capacity"} for i in range(31)]

    res = client.post("/plots/batch", json=_batch(network, specs))

    assert res.status_code == 422, res.text


def test_batch_empty_specs_is_422(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))
    res = TestClient(app).post(
        "/plots/batch", json={"project_id": str(uuid.uuid4()), "specs": []}
    )
    assert res.status_code == 422, res.text


def test_batch_duplicate_keys_are_422(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    network, user = _viewer_network(db, tmp_path)
    authenticate_as(app, user)
    client = TestClient(app)

    specs = [
        {"key": "dup", "kind": "installed_capacity"},
        {"key": "dup", "kind": "capex"},
    ]

    res = client.post("/plots/batch", json=_batch(network, specs))

    assert res.status_code == 422, res.text
