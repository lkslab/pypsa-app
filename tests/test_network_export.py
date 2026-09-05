"""Exporting a network record back to netCDF, on demand.

The only way netcdf leaves the app: nothing is cached or stored, a temp file
is built per request and unlinked once the response has streamed.
"""

from __future__ import annotations

import glob
import shutil
import tempfile
import time
import uuid
from pathlib import Path

import pandas as pd
import pypsa
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.network_ingest import router as ingest_router
from pypsa_app.backend.api.routes.networks import router as networks_router
from pypsa_app.backend.api.routes.tasks import router as tasks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network

pytestmark = pytest.mark.prefect


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (ingest_router, "/networks"),
        (networks_router, "/networks"),
        (tasks_router, "/tasks"),
    )


def upload(client: TestClient, path: Path) -> str:
    """Upload ``path`` and return the queued task id."""
    res = client.post(
        "/networks/",
        files={"file": (path.name, path.read_bytes(), "application/octet-stream")},
    )
    assert res.status_code == 202, res.text
    return res.json()["task_id"]


def await_task(client: TestClient, task_id: str) -> dict:
    """Poll a queued task until it settles, and return its result envelope."""
    for _ in range(200):
        res = client.get(f"/tasks/status/{task_id}")
        assert res.status_code == 200, res.text
        body = res.json()
        if body["state"] in {"SUCCESS", "FAILURE"}:
            return body["result"] or {"status": "error", "error": body["error"]}
        time.sleep(0.05)
    pytest.fail(f"task {task_id} never finished")


def imported_network(client: TestClient, path: Path) -> dict:
    """Upload ``path``, wait for the import, and return the network resource."""
    result = await_task(client, upload(client, path))
    assert result["status"] == "success", result
    network_id = result["data"]["network_id"]
    res = client.get(f"/networks/{network_id}")
    assert res.status_code == 200, res.text
    return res.json()


@pytest.fixture
def uploaded(app: FastAPI, sample_network: pypsa.Network, tmp_path: Path) -> dict:
    """The sample network, uploaded through the API as a fresh record."""
    nc = tmp_path / "grid.nc"
    sample_network.export_to_netcdf(nc)
    return imported_network(TestClient(app), nc)


def test_export_round_trips_the_uploaded_fixture(
    app: FastAPI, sample_network: pypsa.Network, uploaded: dict, tmp_path: Path
) -> None:
    client = TestClient(app)

    res = client.get(f"/networks/{uploaded['id']}/export")

    assert res.status_code == 200, res.text
    assert res.headers["content-type"] == "application/x-netcdf"

    out = tmp_path / "exported.nc"
    out.write_bytes(res.content)
    exported = pypsa.Network(str(out))

    assert list(exported.c.buses.static.index) == list(
        sample_network.c.buses.static.index
    )
    assert list(exported.c.generators.static.index) == list(
        sample_network.c.generators.static.index
    )
    assert pd.DatetimeIndex(exported.snapshots).equals(
        pd.DatetimeIndex(sample_network.snapshots)
    )


def test_export_content_disposition_names_the_file(
    app: FastAPI, uploaded: dict
) -> None:
    client = TestClient(app)

    res = client.get(f"/networks/{uploaded['id']}/export")

    assert res.status_code == 200, res.text
    disposition = res.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert "filename=" in disposition
    assert disposition.endswith('.nc"')


def _temp_nc_files() -> set[str]:
    """Every ``*.nc`` file currently sitting in the system temp dir."""
    return set(glob.glob(str(Path(tempfile.gettempdir()) / "*.nc")))


@pytest.mark.parametrize(
    ("name", "expected_filename"),
    [
        # Some ASCII survives the strip.
        ("网格 café ⚡", "caf.nc"),
        # Nothing does: the "network" fallback kicks in.
        ("网格电网", "network.nc"),
    ],
)
def test_export_of_a_non_ascii_named_network_uses_an_ascii_filename(
    app: FastAPI, uploaded: dict, name: str, expected_filename: str
) -> None:
    """A non-ASCII name must not reach the header verbatim.

    starlette encodes response headers as latin-1, so an un-stripped CJK
    character or emoji would raise UnicodeEncodeError while building the
    response and surface as a generic 500 instead of a download.
    """
    client = TestClient(app)
    patch_res = client.patch(f"/networks/{uploaded['id']}", json={"name": name})
    assert patch_res.status_code == 200, patch_res.text

    res = client.get(f"/networks/{uploaded['id']}/export")

    assert res.status_code == 200, res.text
    disposition = res.headers["content-disposition"]
    disposition.encode("ascii")  # raises if any non-ASCII slipped through
    assert disposition == f'attachment; filename="{expected_filename}"'


def test_export_leaves_no_temp_file_behind_after_a_successful_response(
    app: FastAPI, uploaded: dict
) -> None:
    """The temp file export writes to is gone once the response has streamed.

    TestClient runs starlette BackgroundTasks synchronously, so the unlink
    the export route schedules has already happened by the time this
    assertion runs.
    """
    client = TestClient(app)
    before = _temp_nc_files()

    res = client.get(f"/networks/{uploaded['id']}/export")

    assert res.status_code == 200, res.text
    assert _temp_nc_files() - before == set()


def test_export_of_a_removed_record_is_404(app: FastAPI, uploaded: dict) -> None:
    client = TestClient(app)
    with new_session() as db:
        network = db.get(Network, uuid.UUID(uploaded["id"]))
        shutil.rmtree(network.record_path)

    res = client.get(f"/networks/{uploaded['id']}/export")

    assert res.status_code == 404
