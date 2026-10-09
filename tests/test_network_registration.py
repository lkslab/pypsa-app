"""Registering a network file that lives on the user's own disk.

The local-mode counterpart to uploading: the file is read where it is, never
moved or written to, and what the app keeps is the record it converts the file
into — so deleting the network leaves the user's own file untouched.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pypsa_app.backend.api.routes.networks import local_router
from pypsa_app.backend.api.routes.networks import router as networks_router
from pypsa_app.backend.errors import RegistrationError
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import Network, Project, User
from pypsa_app.backend.services.projects import file_registration as registration_module
from pypsa_app.backend.services.projects.file_registration import (
    register_network_path,
    register_single_file,
)
from pypsa_app.backend.settings import settings
from tests.helpers.networks import clashing_network_file, dtype_clash_network
from tests.helpers.users import add_project

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def app(app_factory, tmp_path: Path) -> FastAPI:
    """The networks routes with data_dir a subdirectory of tmp_path, so a file
    written elsewhere under tmp_path is genuinely outside the app's storage.
    """
    return app_factory(
        (local_router, "/networks"),
        (networks_router, "/networks"),
        data_dir=str(tmp_path / "data"),
    )


def write_nc(path: Path, buses: int = 1, name: str | None = None) -> Path:
    """A minimal valid netCDF network with ``buses`` buses at ``path``.

    Named after its stem unless ``name`` says otherwise ("" for an unnamed
    file, as pypsa-eur writes them).
    """
    n = pypsa.Network()
    n.name = path.stem if name is None else name
    n.set_snapshots(pd.date_range("2024-01-01", periods=3, freq="h"))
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


def _project(db: Session) -> Project:
    """A project the "system" caller can edit, for the route-level tests."""
    return add_project(db, system_user(db))


# --- registering a file ---------------------------------------------------


def test_register_converts_the_file_into_a_record(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    project = _project(db)

    res = TestClient(app).post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    )

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["filename"] == "study.nc"
    assert body["record_missing"] is False
    assert body["components_count"]["Bus"] == 1
    row = row_of(db, body["id"])
    assert row.source_path == str(source_nc)
    assert Path(row.record_path).is_dir()
    assert Path(row.record_path).is_relative_to(settings.networks_path)


def test_registering_without_project_id_is_422(app: FastAPI, source_nc: Path) -> None:
    res = TestClient(app).post("/networks/register", json={"path": str(source_nc)})

    assert res.status_code == 422


def test_register_leaves_the_users_file_untouched(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    project = _project(db)
    before = source_nc.stat().st_mtime_ns

    TestClient(app).post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    )

    assert source_nc.stat().st_mtime_ns == before


def test_registering_an_xlsx_file_works_the_same(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    project = _project(db)
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=3, freq="h"))
    n.add("Bus", "b0")
    source = tmp_path / "nets" / "study.xlsx"
    source.parent.mkdir(parents=True, exist_ok=True)
    n.export_to_excel(source)

    res = TestClient(app).post(
        "/networks/register",
        json={"path": str(source), "project_id": str(project.id)},
    )

    assert res.status_code == 201, res.text
    assert res.json()["components_count"]["Bus"] == 1


# --- naming ------------------------------------------------------------------


def test_register_uses_the_given_name(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    project = _project(db)
    res = TestClient(app).post(
        "/networks/register",
        json={
            "path": str(source_nc),
            "project_id": str(project.id),
            "name": "Base case",
        },
    )

    assert res.status_code == 201, res.text
    assert res.json()["name"] == "Base case"


def test_an_unnamed_file_registers_under_its_stem(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    project = _project(db)
    source = write_nc(tmp_path / "nets" / "base_s_50_2030.nc", name="")

    res = TestClient(app).post(
        "/networks/register", json={"path": str(source), "project_id": str(project.id)}
    )

    assert res.status_code == 201, res.text
    assert res.json()["name"] == "base_s_50_2030"


def test_the_files_own_name_beats_the_stem(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    project = _project(db)
    source = write_nc(tmp_path / "nets" / "other.nc", name="pypsa-eur base")

    res = TestClient(app).post(
        "/networks/register", json={"path": str(source), "project_id": str(project.id)}
    )

    assert res.status_code == 201, res.text
    assert res.json()["name"] == "pypsa-eur base"


def test_reregistering_keeps_a_name_the_user_set_unless_given_a_new_one(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    project = _project(db)
    client = TestClient(app)
    network_id = client.post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    ).json()["id"]
    assert (
        client.patch(f"/networks/{network_id}", json={"name": "renamed"}).status_code
        == 200
    )

    again = client.post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    )
    assert again.status_code == 201, again.text
    assert again.json()["id"] == network_id
    assert again.json()["name"] == "renamed"

    renamed = client.post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id), "name": "v2"},
    )
    assert renamed.json()["id"] == network_id
    assert renamed.json()["name"] == "v2"


def test_a_blank_name_is_refused(app: FastAPI, source_nc: Path) -> None:
    res = TestClient(app).post(
        "/networks/register", json={"path": str(source_nc), "name": ""}
    )

    assert res.status_code == 422


def test_reregistering_a_changed_file_refreshes_the_same_row(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    project = _project(db)
    client = TestClient(app)
    first = client.post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    ).json()
    superseded = row_of(db, first["id"]).record_path
    write_nc(source_nc, buses=3)

    res = client.post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    )

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["id"] == first["id"]
    assert body["components_count"]["Bus"] == 3
    # Refresh appends to history rather than replacing the row.
    assert len(db.scalars(select(Network)).all()) == 1
    assert len(body["update_history"]) == len(first["update_history"]) + 1
    # The record it read before is gone, replaced by the one it just wrote.
    db.expire_all()
    assert row_of(db, first["id"]).record_path != superseded
    assert not Path(superseded).exists()


def test_reregistering_refreshes_the_rename_note(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    """The note tracks the file as it is now, set by a clash and cleared once clean."""
    project = _project(db)
    client = TestClient(app)
    body = {"path": str(source_nc), "project_id": str(project.id)}

    def register() -> str | None:
        network_id = client.post("/networks/register", json=body).json()["id"]
        db.expire_all()
        return row_of(db, network_id).rename_note

    assert register() is None
    clashing_network_file(source_nc)
    assert register() == (
        "3 clashing names were suffixed with their component type: "
        "Link 1, Load 1, Store 1."
    )
    write_nc(source_nc, buses=2)
    assert register() is None
    assert len(db.scalars(select(Network)).all()) == 1


def test_reregistering_an_unchanged_file_returns_the_same_row(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    project = _project(db)
    client = TestClient(app)
    first = client.post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    ).json()

    res = client.post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    )

    assert res.json()["id"] == first["id"]
    assert len(db.scalars(select(Network)).all()) == 1


def test_two_files_with_identical_contents_are_two_networks(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    """Rows are keyed by where the file lives, not by what is in it."""
    project = _project(db)
    first_nc = write_nc(tmp_path / "nets" / "first.nc")
    second_nc = write_nc(tmp_path / "nets" / "second.nc")
    client = TestClient(app)

    first = client.post(
        "/networks/register",
        json={"path": str(first_nc), "project_id": str(project.id)},
    )
    second = client.post(
        "/networks/register",
        json={"path": str(second_nc), "project_id": str(project.id)},
    )

    assert first.json()["id"] != second.json()["id"]
    assert len(db.scalars(select(Network)).all()) == 2


def test_registering_an_unreadable_file_is_refused(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    """A picker can hand us any .nc-named file, including one that is not one."""
    project = _project(db)
    garbage = tmp_path / "nets" / "garbage.nc"
    garbage.parent.mkdir(parents=True, exist_ok=True)
    garbage.write_bytes(b"definitely not netCDF")

    res = TestClient(app).post(
        "/networks/register",
        json={"path": str(garbage), "project_id": str(project.id)},
    )

    assert res.status_code == 422, res.text
    assert "garbage.nc could not be read as a network" in res.json()["detail"]
    assert not db.scalars(select(Network)).all()


def write_unconvertible_nc(path: Path) -> Path:
    """A valid netCDF network datarecord cannot represent.

    One record attribute has one dtype, so `voltage` as an integer on Bus and
    a float on Line loads fine but cannot be stored.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    dtype_clash_network().export_to_netcdf(path)
    return path


def break_conversion(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every record write fail, standing in for what datarecord refuses."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("no record for you")

    monkeypatch.setattr("pypsa_app.backend.kernel.record.write_record", refuse)


def test_an_uppercase_suffix_registers_fine(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    """pypsa picks its reader by literal suffix; the app lowers it on the way in."""
    project = _project(db)
    source = write_nc(tmp_path / "nets" / "STUDY.NC")

    res = TestClient(app).post(
        "/networks/register",
        json={"path": str(source), "project_id": str(project.id)},
    )

    assert res.status_code == 201, res.text
    assert res.json()["filename"] == "STUDY.NC"


def test_a_file_that_cannot_be_converted_is_refused_not_a_server_error(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    project = _project(db)
    source = write_unconvertible_nc(tmp_path / "nets" / "toy.nc")

    res = TestClient(app).post(
        "/networks/register",
        json={"path": str(source), "project_id": str(project.id)},
    )

    assert res.status_code == 422, res.text
    # The record layer's own reason, prefixed by the file, never a bare "unreadable".
    detail = res.json()["detail"]
    assert detail.startswith("toy.nc: ")
    assert "custom attribute 'voltage'" in detail
    assert str(tmp_path) not in detail
    assert not db.scalars(select(Network)).all()
    # The user dir may exist, but nothing was written inside it.
    assert not list(settings.networks_path.glob("*/*"))


def test_the_service_refuses_an_unconvertible_file_too(
    app: FastAPI, tmp_path: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI registers through the service, so it must refuse, not traceback."""
    source = write_nc(tmp_path / "nets" / "toy.nc")
    break_conversion(monkeypatch)

    user = system_user(db)
    with pytest.raises(RegistrationError) as excinfo:
        register_network_path(db, source, user, _project(db))

    assert excinfo.value.status_code == 422


def test_a_file_that_stops_converting_is_refused_on_refresh(
    app: FastAPI, source_nc: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    client = TestClient(app)
    first = client.post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    ).json()
    record_path = row_of(db, first["id"]).record_path
    break_conversion(monkeypatch)

    res = client.post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    )

    assert res.status_code == 422, res.text
    db.expire_all()
    assert row_of(db, first["id"]).record_path == record_path
    assert Path(record_path).is_dir()


def test_a_refresh_that_fails_after_writing_leaves_no_orphan_record(
    app: FastAPI, source_nc: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refresh writes before it reads metadata, so it owns that directory."""
    project = _project(db)
    client = TestClient(app)
    first = client.post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    ).json()
    record_path = row_of(db, first["id"]).record_path

    def _boom(*_args: object, **_kwargs: object) -> None:
        msg = "metadata parse failed"
        raise ValueError(msg)

    monkeypatch.setattr(
        "pypsa_app.backend.services.projects.file_registration.extract_network_info",
        _boom,
    )

    user = system_user(db)
    with pytest.raises(ValueError, match="metadata parse failed"):
        register_network_path(db, source_nc, user, project)

    db.expire_all()
    assert row_of(db, first["id"]).record_path == record_path
    # The row's own record, and nothing the failed refresh left beside it.
    siblings = [p for p in Path(record_path).parent.iterdir() if p.is_dir()]
    assert siblings == [Path(record_path)]


def test_a_registered_file_that_turns_to_garbage_is_refused_on_refresh(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    project = _project(db)
    client = TestClient(app)
    first = client.post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    ).json()
    record_path = row_of(db, first["id"]).record_path
    source_nc.write_bytes(b"truncated mid-write")

    res = client.post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    )

    assert res.status_code == 422, res.text
    # The row keeps the record it had rather than half of the new file's.
    db.expire_all()
    assert row_of(db, first["id"]).record_path == record_path
    assert Path(record_path).is_dir()


def test_deleting_a_registered_network_leaves_the_file_alone(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    project = _project(db)
    client = TestClient(app)
    network_id = client.post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    ).json()["id"]

    res = client.delete(f"/networks/{network_id}")

    assert res.status_code == 200, res.text
    assert row_of(db, network_id) is None
    assert source_nc.is_file()


def test_record_missing_flips_once_the_record_is_gone(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    import shutil

    project = _project(db)
    client = TestClient(app)
    network_id = client.post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    ).json()["id"]

    shutil.rmtree(row_of(db, network_id).record_path)

    assert client.get(f"/networks/{network_id}").json()["record_missing"] is True


def test_registering_a_missing_file_is_a_404(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    project = _project(db)
    res = TestClient(app).post(
        "/networks/register",
        json={"path": str(tmp_path / "gone.nc"), "project_id": str(project.id)},
    )

    assert res.status_code == 404


def test_registering_a_file_of_another_type_is_refused(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    project = _project(db)
    other = tmp_path / "notes.txt"
    other.write_text("x")

    res = TestClient(app).post(
        "/networks/register",
        json={"path": str(other), "project_id": str(project.id)},
    )

    assert res.status_code == 422
    assert ".nc" in res.json()["detail"]


def test_registering_a_directory_is_refused(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    project = _project(db)
    directory = tmp_path / "results.nc"
    directory.mkdir()

    res = TestClient(app).post(
        "/networks/register",
        json={"path": str(directory), "project_id": str(project.id)},
    )

    assert res.status_code == 404


def test_registering_a_relative_path_is_refused(app: FastAPI, db: Session) -> None:
    project = _project(db)
    res = TestClient(app).post(
        "/networks/register",
        json={"path": "study.nc", "project_id": str(project.id)},
    )

    assert res.status_code == 422
    assert "absolute" in res.json()["detail"]


# --- reading a registered network -----------------------------------------


def test_component_data_reads_a_registered_network(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    """Registration is pointless if every later read is refused as traversal."""
    project = _project(db)
    client = TestClient(app)
    network_id = client.post(
        "/networks/register",
        json={"path": str(source_nc), "project_id": str(project.id)},
    ).json()["id"]

    res = client.get(f"/networks/{network_id}/components/Bus")

    assert res.status_code == 200, res.text
    assert res.json()["index"] == ["b0"]


# --- the service, directly ------------------------------------------------


def test_register_network_path_returns_the_row(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    user = system_user(db)
    network = register_network_path(db, source_nc, user, _project(db))

    assert network.source_path == str(source_nc)
    assert Path(network.record_path).is_dir()


def test_register_network_path_refuses_a_relative_path(
    app: FastAPI, db: Session
) -> None:
    user = system_user(db)
    with pytest.raises(RegistrationError) as excinfo:
        register_network_path(db, Path("study.nc"), user, _project(db))

    assert excinfo.value.status_code == 422


def test_register_single_file_creates_a_stem_named_project(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    user = system_user(db)

    network = register_single_file(db, source_nc, user)

    assert network.source_path == str(source_nc)
    project = db.get(Project, network.project_id)
    assert project.name == source_nc.stem


def test_register_single_file_reuses_the_same_project_and_row(
    app: FastAPI, source_nc: Path, db: Session
) -> None:
    user = system_user(db)

    first = register_single_file(db, source_nc, user)
    second = register_single_file(db, source_nc, user)

    assert second.id == first.id
    assert second.project_id == first.project_id
    assert len(db.scalars(select(Network)).all()) == 1
    assert (
        len(db.scalars(select(Project).where(Project.name == source_nc.stem)).all())
        == 1
    )


def test_register_single_file_refuses_a_missing_file_without_creating_a_project(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    user = system_user(db)
    gone = tmp_path / "gone.nc"

    with pytest.raises(RegistrationError):
        register_single_file(db, gone, user)

    assert not db.scalars(select(Project).where(Project.name == gone.stem)).all()


def test_register_single_file_failure_leaves_no_project_behind(
    app: FastAPI, tmp_path: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unreadable file only fails once its stem project already exists."""
    user = system_user(db)
    garbage = tmp_path / "garbage.nc"
    garbage.write_bytes(b"definitely not netCDF")

    created: list[Project] = []
    original_create_project = registration_module.create_project

    def _spy_create_project(*args: object, **kwargs: object) -> Project:
        project = original_create_project(*args, **kwargs)  # type: ignore[arg-type]
        created.append(project)
        return project

    monkeypatch.setattr(registration_module, "create_project", _spy_create_project)

    with pytest.raises(RegistrationError):
        register_single_file(db, garbage, user)

    assert not db.scalars(select(Project).where(Project.name == garbage.stem)).all()
    assert not db.scalars(select(Network)).all()
    assert len(created) == 1
    assert not project_dir(created[0]).exists()


def test_register_single_file_failure_on_reuse_keeps_the_existing_project(
    app: FastAPI, source_nc: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reuse path must never delete a project it did not create."""
    user = system_user(db)
    network = register_single_file(db, source_nc, user)
    project_id = network.project_id
    break_conversion(monkeypatch)

    with pytest.raises(RegistrationError):
        register_single_file(db, source_nc, user)

    assert db.get(Project, project_id) is not None
