"""Uploading a network file, end to end: route, import flow, record, read back.

The three accepted source formats all reach the same place — a record directory
the component route can serve — and anything else is refused before a task is
queued at all.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pypsa
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pypsa_app.backend.api.routes.network_ingest import router as ingest_router
from pypsa_app.backend.api.routes.networks import router as networks_router
from pypsa_app.backend.api.routes.tasks import router as tasks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network, ProjectRole
from pypsa_app.backend.settings import settings
from tests.helpers.networks import await_task, imported_network, upload
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from sqlalchemy.orm import Session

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


@pytest.mark.parametrize("suffix", [".nc", ".h5", ".xlsx"])
def test_each_accepted_format_imports_into_a_readable_record(
    app: FastAPI, sources: dict[str, Path], suffix: str, db: Session
) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))

    body = imported_network(client, sources[suffix], str(project.id))

    assert body["filename"] == f"grid{suffix}"
    # The sample network carries no name of its own, so the stem labels it.
    assert body["name"] == "grid"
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
    app: FastAPI, sources: dict[str, Path], db: Session
) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))

    body = imported_network(client, sources[".nc"], str(project.id))

    assert body["record_missing"] is False
    assert list(settings.networks_path.rglob("_upload_*")) == []


def test_a_queueing_failure_does_not_orphan_the_uploaded_temp_file(
    app: FastAPI, sources: dict[str, Path], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 503 while the task backend is still starting up must not leak a temp file."""
    from pypsa_app.backend.api.routes import network_ingest
    from pypsa_app.backend.errors import TaskBackendUnavailableError

    async def failing_queue_task(*args: object, **kwargs: object) -> None:
        msg = "Task backend is starting up, retry shortly"
        raise TaskBackendUnavailableError(msg)

    monkeypatch.setattr(network_ingest, "queue_task", failing_queue_task)
    client = TestClient(app)
    project = add_project(db, admin_user(db))

    res = client.post(
        "/networks/",
        files={
            "file": (
                sources[".nc"].name,
                sources[".nc"].read_bytes(),
                "application/octet-stream",
            )
        },
        data={"project_id": str(project.id)},
    )

    assert res.status_code == 503
    assert list(settings.networks_path.rglob("_upload_*")) == []


def test_two_identical_uploads_are_two_networks(
    app: FastAPI, sources: dict[str, Path], db: Session
) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))

    first = imported_network(client, sources[".nc"], str(project.id))
    second = imported_network(client, sources[".nc"], str(project.id))

    assert first["id"] != second["id"]
    with new_session() as db:
        records = {n.record_path for n in db.scalars(select(Network)).all()}
    assert len(records) == 2


def test_an_unsupported_extension_is_refused_before_a_task_is_queued(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    archive = tmp_path / "grid.zip"
    archive.write_bytes(b"PK\x03\x04")
    project = add_project(db, admin_user(db))

    res = TestClient(app).post(
        "/networks/",
        files={"file": (archive.name, archive.read_bytes())},
        data={"project_id": str(project.id)},
    )

    assert res.status_code == 422
    assert res.json()["detail"] == "Only .h5, .nc, .xlsx files are accepted"
    with new_session() as fresh:
        assert not fresh.scalars(select(Network)).all()


def test_an_upload_over_the_limit_is_a_413_and_leaves_no_temp_file(
    app: FastAPI, tmp_path: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "max_upload_size_mb", 1)
    oversized = tmp_path / "big.nc"
    oversized.write_bytes(b"x" * (2 * 1024 * 1024))
    project = add_project(db, admin_user(db))

    res = TestClient(app).post(
        "/networks/",
        files={
            "file": (
                oversized.name,
                oversized.read_bytes(),
                "application/octet-stream",
            )
        },
        data={"project_id": str(project.id)},
    )

    assert res.status_code == 413, res.text
    assert list(settings.networks_path.rglob("_upload_*")) == []


def test_a_corrupt_source_fails_the_task_and_files_no_network(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    corrupt = tmp_path / "broken.nc"
    corrupt.write_bytes(b"not netCDF at all")
    client = TestClient(app)
    project = add_project(db, admin_user(db))

    result = await_task(client, upload(client, corrupt, str(project.id)))

    assert result["status"] == "error", result
    # The message names the file the user knows, not the internal temp name.
    assert "broken.nc" in result["error"]
    with new_session() as fresh:
        assert not fresh.scalars(select(Network)).all()
    # No orphan record directory either: the user dir holds no subdirectory.
    assert not [p for p in settings.networks_path.rglob("*/*") if p.is_dir()]


def test_a_failed_import_tells_the_client_nothing_about_the_storage(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    """The reader's own message would name the file it choked on, path and all.

    Conversion failures are ValueErrors, which the task sanitizer passes to the
    client verbatim, so the message the record boundary writes is the message
    the client reads — it has to name no path and no user of ours.
    """
    corrupt = tmp_path / "broken.nc"
    corrupt.write_bytes(b"not netCDF at all")
    client = TestClient(app)
    project = add_project(db, admin_user(db))

    error = await_task(client, upload(client, corrupt, str(project.id)))["error"]

    assert error
    assert "/" not in error
    for user_dir in settings.networks_path.iterdir():
        assert user_dir.name not in error


def test_an_unconvertible_network_fails_the_task_without_naming_a_path(
    app: FastAPI, tmp_path: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file pypsa reads happily but datarecord cannot store.

    Names shared across types are renamed on the way in, so the refusal is
    stood in for by a writer that fails outright.
    """
    fine = pypsa.Network()
    fine.add("Bus", "b")
    fine.export_to_netcdf(tmp_path / "toy.nc")

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError(f"wrote nothing under {tmp_path}")

    monkeypatch.setattr("pypsa_app.backend.services.record.write_record", refuse)
    client = TestClient(app)
    project = add_project(db, admin_user(db))

    result = await_task(client, upload(client, tmp_path / "toy.nc", str(project.id)))

    assert result["status"] == "error", result
    assert "/" not in result["error"]
    with new_session() as fresh:
        assert not fresh.scalars(select(Network)).all()


def test_a_url_of_an_unsupported_type_is_refused(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))

    res = TestClient(app).post(
        "/networks/from-url",
        json={"url": "https://example.com/grid.zip", "project_id": str(project.id)},
    )

    assert res.status_code == 422
    assert res.json()["detail"] == "Only .h5, .nc, .xlsx files are accepted"


# ---------------------------------------------------------------------------
# Project attachment
# ---------------------------------------------------------------------------


def test_upload_without_project_id_is_422(
    app: FastAPI, sources: dict[str, Path]
) -> None:
    res = TestClient(app).post(
        "/networks/",
        files={"file": (sources[".nc"].name, sources[".nc"].read_bytes())},
    )

    assert res.status_code == 422


def test_from_url_without_project_id_is_422(app: FastAPI) -> None:
    res = TestClient(app).post(
        "/networks/from-url", json={"url": "https://example.com/grid.nc"}
    )

    assert res.status_code == 422


def test_upload_with_project_id_where_the_caller_is_viewer_is_403(
    app: FastAPI, sources: dict[str, Path], db: Session
) -> None:
    project = add_project(db, add_user(db))
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).post(
        "/networks/",
        data={"project_id": str(project.id)},
        files={"file": (sources[".nc"].name, sources[".nc"].read_bytes())},
    )

    assert res.status_code == 403


def test_upload_with_an_unknown_project_id_is_404(
    app: FastAPI, sources: dict[str, Path]
) -> None:
    res = TestClient(app).post(
        "/networks/",
        data={"project_id": str(uuid.uuid4())},
        files={"file": (sources[".nc"].name, sources[".nc"].read_bytes())},
    )

    assert res.status_code == 404
