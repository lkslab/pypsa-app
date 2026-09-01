"""Registering a `.nc` file that lives on the user's own disk.

The local-mode counterpart to uploading: the file is referenced where it is,
never copied into the app's data dir, and deleting the network only forgets the
row. These drive the local router the way the desktop UI does, against real
netCDF files written outside `data_dir`.
"""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

import pypsa
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.networks import local_router
from pypsa_app.backend.api.routes.networks import router as networks_router
from pypsa_app.backend.models import Network, User
from pypsa_app.backend.services.network import (
    NetworkRegistrationError,
    register_network_path,
)
from pypsa_app.backend.settings import settings


@pytest.fixture
def app(app_factory, tmp_path: Path) -> FastAPI:
    """The networks routes with data_dir a subdirectory of tmp_path.

    So a file written elsewhere under tmp_path is genuinely outside the app's
    storage, which is the situation registration exists for.
    """
    return app_factory(
        (local_router, "/networks"),
        (networks_router, "/networks"),
        data_dir=str(tmp_path / "data"),
    )


def write_nc(path: Path, buses: int = 1) -> Path:
    """A minimal valid netCDF network with ``buses`` buses at ``path``."""
    n = pypsa.Network()
    n.name = path.stem
    for i in range(buses):
        n.add("Bus", f"b{i}")
    path.parent.mkdir(parents=True, exist_ok=True)
    n.export_to_netcdf(path)
    return path


@pytest.fixture
def source_nc(tmp_path: Path) -> Path:
    """A network file in the user's own directory, outside data_dir."""
    return write_nc(tmp_path / "nets" / "study.nc")


def row_of(db: Session, network_id: str) -> Network:
    return db.get(Network, uuid.UUID(network_id))


def system_user(db: Session) -> User:
    return db.scalar(select(User).where(User.username == "system"))


# --- registering a file ---------------------------------------------------


def test_register_references_the_file_where_it_is(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    res = TestClient(app).post("/networks/register", json={"path": str(source_nc)})

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["filename"] == "study.nc"
    assert body["file_missing"] is False
    assert body["components_count"]["Bus"] == 1
    assert row_of(db, body["id"]).file_path == str(source_nc)


def test_register_leaves_the_data_dir_empty(
    app: FastAPI, source_nc: Path, tmp_path: Path
) -> None:
    before = source_nc.stat().st_mtime_ns

    TestClient(app).post("/networks/register", json={"path": str(source_nc)})

    assert source_nc.stat().st_mtime_ns == before
    assert not list((tmp_path / "data").rglob("*.nc"))


def test_reregistering_a_changed_file_refreshes_the_same_row(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    client = TestClient(app)
    first = client.post("/networks/register", json={"path": str(source_nc)}).json()
    write_nc(source_nc, buses=3)

    res = client.post("/networks/register", json={"path": str(source_nc)})

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["id"] == first["id"]
    assert body["components_count"]["Bus"] == 3
    assert body["file_hash"] != first["file_hash"]
    # One row, and the refresh is recorded rather than replacing the history.
    assert len(db.scalars(select(Network)).all()) == 1
    assert len(body["update_history"]) == len(first["update_history"]) + 1


def test_reregistering_an_unchanged_file_returns_the_same_row(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    client = TestClient(app)
    first = client.post("/networks/register", json={"path": str(source_nc)}).json()

    res = client.post("/networks/register", json={"path": str(source_nc)})

    assert res.json()["id"] == first["id"]
    assert len(db.scalars(select(Network)).all()) == 1


def test_reregistering_contents_another_row_already_holds_is_a_409(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    """One row per (user, contents) is a constraint, so the clash is reported."""
    first_nc = write_nc(tmp_path / "nets" / "first.nc", buses=1)
    second_nc = write_nc(tmp_path / "nets" / "second.nc", buses=2)
    client = TestClient(app)
    client.post("/networks/register", json={"path": str(first_nc)})
    second = client.post("/networks/register", json={"path": str(second_nc)}).json()
    shutil.copy(first_nc, second_nc)

    res = client.post("/networks/register", json={"path": str(second_nc)})

    assert res.status_code == 409, res.text
    assert "first.nc" in res.json()["detail"]
    # Both rows survive untouched, so nothing was half-refreshed.
    assert len(db.scalars(select(Network)).all()) == 2
    assert row_of(db, second["id"]).file_hash == second["file_hash"]


def test_registering_an_unreadable_file_is_refused(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    """A picker can hand us any .nc-named file, including one that is not one."""
    garbage = tmp_path / "nets" / "garbage.nc"
    garbage.parent.mkdir(parents=True, exist_ok=True)
    garbage.write_bytes(b"definitely not netCDF")

    res = TestClient(app).post("/networks/register", json={"path": str(garbage)})

    assert res.status_code == 422, res.text
    assert "not a readable netCDF network" in res.json()["detail"]
    assert not db.scalars(select(Network)).all()


def test_a_registered_file_that_turns_to_garbage_is_refused_on_refresh(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    client = TestClient(app)
    first = client.post("/networks/register", json={"path": str(source_nc)}).json()
    source_nc.write_bytes(b"truncated mid-write")

    res = client.post("/networks/register", json={"path": str(source_nc)})

    assert res.status_code == 422, res.text
    # The row keeps the metadata it had rather than half of the new file's.
    assert row_of(db, first["id"]).file_hash == first["file_hash"]


def test_deleting_a_registered_network_leaves_the_file_alone(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    client = TestClient(app)
    network_id = client.post(
        "/networks/register", json={"path": str(source_nc)}
    ).json()["id"]

    res = client.delete(f"/networks/{network_id}")

    assert res.status_code == 200, res.text
    assert "removed from database" in res.json()["message"]
    assert row_of(db, network_id) is None
    assert source_nc.is_file()


def test_file_missing_flips_once_the_file_is_gone(
    app: FastAPI, source_nc: Path
) -> None:
    client = TestClient(app)
    network_id = client.post(
        "/networks/register", json={"path": str(source_nc)}
    ).json()["id"]

    source_nc.unlink()

    assert client.get(f"/networks/{network_id}").json()["file_missing"] is True


def test_registering_a_missing_file_is_a_404(app: FastAPI, tmp_path: Path) -> None:
    res = TestClient(app).post(
        "/networks/register", json={"path": str(tmp_path / "gone.nc")}
    )

    assert res.status_code == 404


def test_registering_a_non_netcdf_file_is_refused(
    app: FastAPI, tmp_path: Path
) -> None:
    other = tmp_path / "notes.txt"
    other.write_text("x")

    res = TestClient(app).post("/networks/register", json={"path": str(other)})

    assert res.status_code == 422
    assert ".nc" in res.json()["detail"]


def test_registering_a_directory_is_refused(app: FastAPI, tmp_path: Path) -> None:
    directory = tmp_path / "results.nc"
    directory.mkdir()

    res = TestClient(app).post("/networks/register", json={"path": str(directory)})

    assert res.status_code == 404


def test_registering_a_relative_path_is_refused(app: FastAPI) -> None:
    res = TestClient(app).post("/networks/register", json={"path": "study.nc"})

    assert res.status_code == 422
    assert "absolute" in res.json()["detail"]


# --- reading a registered network -----------------------------------------


def test_component_data_reads_a_file_outside_the_data_dir(
    app: FastAPI, source_nc: Path
) -> None:
    """Registration is pointless if every later read is refused as traversal."""
    client = TestClient(app)
    network_id = client.post(
        "/networks/register", json={"path": str(source_nc)}
    ).json()["id"]

    res = client.get(f"/networks/{network_id}/components/Bus")

    assert res.status_code == 200, res.text
    assert res.json()["index"] == ["b0"]


# --- the service, directly ------------------------------------------------


def test_register_network_path_reports_no_created_path(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    """Nothing was moved, so the caller owns no new file to clean up."""
    result = register_network_path(db, source_nc, system_user(db))

    assert result.created_path is None
    assert result.network.file_path == str(source_nc)
    assert not Path(settings.networks_path).exists()


def test_register_network_path_refuses_a_relative_path(
    app: FastAPI, db: Session
) -> None:
    with pytest.raises(NetworkRegistrationError) as excinfo:
        register_network_path(db, Path("study.nc"), system_user(db))

    assert excinfo.value.status_code == 422
