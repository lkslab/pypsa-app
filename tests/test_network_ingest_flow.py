"""Uploading a network file, end to end: route, import flow, record, read back.

The three accepted source formats all reach the same place — a record directory
the component route can serve — and anything else is refused before a task is
queued at all.
"""

from __future__ import annotations

import time
from pathlib import Path

import pypsa
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from pypsa_app.backend.api.routes.network_ingest import router as ingest_router
from pypsa_app.backend.api.routes.networks import router as networks_router
from pypsa_app.backend.api.routes.tasks import router as tasks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network
from pypsa_app.backend.settings import settings

pytestmark = pytest.mark.prefect


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (ingest_router, "/networks"),
        (networks_router, "/networks"),
        (tasks_router, "/tasks"),
    )


@pytest.fixture
def sources(sample_network: pypsa.Network, tmp_path: Path) -> dict[str, Path]:
    """The same tiny network exported to each accepted source format."""
    nc = tmp_path / "grid.nc"
    h5 = tmp_path / "grid.h5"
    xlsx = tmp_path / "grid.xlsx"
    sample_network.export_to_netcdf(nc)
    sample_network.export_to_hdf5(h5)
    sample_network.export_to_excel(xlsx)
    return {".nc": nc, ".h5": h5, ".xlsx": xlsx}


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
            # A flow that raised still settles as SUCCESS carrying an error
            # envelope, so the envelope is what the caller has to read.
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


@pytest.mark.parametrize("suffix", [".nc", ".h5", ".xlsx"])
def test_each_accepted_format_imports_into_a_readable_record(
    app: FastAPI, sources: dict[str, Path], suffix: str
) -> None:
    client = TestClient(app)

    body = imported_network(client, sources[suffix])

    assert body["filename"] == f"grid{suffix}"
    assert body["components_count"]["Bus"] == 1
    assert body["components_count"]["Generator"] == 1
    assert body["dimensions"]["timesteps"]["count"] == 3
    assert body["record_size"] > 0
    assert body["record_missing"] is False

    # The record is what later reads go through, so read one back.
    comp = client.get(f"/networks/{body['id']}/components/Generator")
    assert comp.status_code == 200, comp.text
    assert comp.json()["index"] == ["g0"]


def test_the_uploaded_source_file_does_not_outlive_the_import(
    app: FastAPI, sources: dict[str, Path]
) -> None:
    client = TestClient(app)

    body = imported_network(client, sources[".nc"])

    assert body["record_missing"] is False
    assert list(settings.networks_path.rglob("_upload_*")) == []


def test_a_queueing_failure_does_not_orphan_the_uploaded_temp_file(
    app: FastAPI, sources: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 503 while the task backend is still starting up must not leak a temp file."""
    from fastapi import HTTPException

    from pypsa_app.backend.api.routes import network_ingest

    async def failing_queue_task(*args: object, **kwargs: object) -> None:
        raise HTTPException(503, "Task backend is starting up, retry shortly")

    monkeypatch.setattr(network_ingest, "queue_task", failing_queue_task)
    client = TestClient(app)

    res = client.post(
        "/networks/",
        files={
            "file": (
                sources[".nc"].name,
                sources[".nc"].read_bytes(),
                "application/octet-stream",
            )
        },
    )

    assert res.status_code == 503
    assert list(settings.networks_path.rglob("_upload_*")) == []


def test_two_identical_uploads_are_two_networks(
    app: FastAPI, sources: dict[str, Path]
) -> None:
    client = TestClient(app)

    first = imported_network(client, sources[".nc"])
    second = imported_network(client, sources[".nc"])

    assert first["id"] != second["id"]
    with new_session() as db:
        records = {n.record_path for n in db.scalars(select(Network)).all()}
    assert len(records) == 2


def test_an_unsupported_extension_is_refused_before_a_task_is_queued(
    app: FastAPI, tmp_path: Path
) -> None:
    archive = tmp_path / "grid.zip"
    archive.write_bytes(b"PK\x03\x04")

    res = TestClient(app).post(
        "/networks/", files={"file": (archive.name, archive.read_bytes())}
    )

    assert res.status_code == 400
    assert res.json()["detail"] == "Only .h5, .nc, .xlsx files are accepted"
    with new_session() as db:
        assert not db.scalars(select(Network)).all()


def test_a_corrupt_source_fails_the_task_and_files_no_network(
    app: FastAPI, tmp_path: Path
) -> None:
    corrupt = tmp_path / "broken.nc"
    corrupt.write_bytes(b"not netCDF at all")
    client = TestClient(app)

    result = await_task(client, upload(client, corrupt))

    assert result["status"] == "error", result
    # The message names the file the user knows, not the internal temp name.
    assert "broken.nc" in result["error"]
    with new_session() as db:
        assert not db.scalars(select(Network)).all()
    # No orphan record directory either: the user dir holds no subdirectory.
    assert not [p for p in settings.networks_path.rglob("*/*") if p.is_dir()]


def test_a_failed_import_tells_the_client_nothing_about_the_storage(
    app: FastAPI, tmp_path: Path
) -> None:
    """The reader's own message would name the file it choked on, path and all.

    Conversion failures are ValueErrors, which the task sanitizer passes to the
    client verbatim, so the message the record boundary writes is the message
    the client reads — it has to name no path and no user of ours.
    """
    corrupt = tmp_path / "broken.nc"
    corrupt.write_bytes(b"not netCDF at all")
    client = TestClient(app)

    error = await_task(client, upload(client, corrupt))["error"]

    assert error
    assert "/" not in error
    for user_dir in settings.networks_path.iterdir():
        assert user_dir.name not in error


def test_an_unconvertible_network_fails_the_task_without_naming_a_path(
    app: FastAPI, tmp_path: Path
) -> None:
    """A file pypsa reads happily but datarecord cannot store.

    The record format keys members by name across component types, so a name
    claimed twice is refused by the writer.
    """
    unconvertible = pypsa.Network()
    unconvertible.add("Carrier", "same")
    unconvertible.add("Bus", "same", carrier="same")
    unconvertible.export_to_netcdf(tmp_path / "toy.nc")
    client = TestClient(app)

    result = await_task(client, upload(client, tmp_path / "toy.nc"))

    assert result["status"] == "error", result
    assert "/" not in result["error"]
    with new_session() as db:
        assert not db.scalars(select(Network)).all()


def test_a_url_of_an_unsupported_type_is_refused(app: FastAPI) -> None:
    res = TestClient(app).post(
        "/networks/from-url", json={"url": "https://example.com/grid.zip"}
    )

    assert res.status_code == 400
    assert res.json()["detail"] == "Only .h5, .nc, .xlsx files are accepted"
