"""The project workdir store, unit level.

The store owns every workdir path decision. Covers key-based resolution and its
escape guards, the dotfile-hiding listing, the size-limited write, promotion of
run outputs into Network rows, and the create/delete wiring around it.
"""

import shutil
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, Run, User, Visibility
from pypsa_app.backend.services.network import delete_network_and_file
from pypsa_app.backend.services.project import delete_project_cascade
from pypsa_app.backend.services.project_workdir import (
    WorkdirEntry,
    ensure_project_dirs,
    list_workdir,
    project_dir,
    promote_network,
    resolve_workdir_file,
    write_workdir_file,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import InvalidPathError


@pytest.fixture
def store_env(app_factory):
    """An app, its admin user, and a project whose workdir tree exists."""
    app_factory()
    with new_session() as db:
        user = db.scalars(sa.select(User)).one()
        project = Project(user_id=user.id, name="p", visibility=Visibility.PRIVATE)
        db.add(project)
        db.commit()
        db.refresh(project)
        ensure_project_dirs(project.id)
        yield db, user, project


def put_file(project_id: uuid.UUID, rel_path: str, data: bytes = b"x") -> Path:
    path = project_dir(project_id) / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


# --- resolution -----------------------------------------------------------


def test_project_dir_is_keyed_under_projects_path(app_factory) -> None:
    app_factory()
    project_id = uuid.uuid4()

    path = project_dir(project_id)

    assert path == settings.projects_path / str(project_id)
    assert not path.exists()


def test_explicit_projects_root_wins(app_factory, tmp_path: Path) -> None:
    app_factory(projects_root=str(tmp_path / "proot"))

    assert settings.projects_path == tmp_path / "proot"


def test_ensure_creates_the_workdir_tree(store_env) -> None:
    _db, _user, project = store_env

    root = project_dir(project.id)
    assert (root / "data").is_dir()
    assert (root / "networks").is_dir()


def test_resolve_returns_the_file_inside_the_workdir(store_env) -> None:
    _db, _user, project = store_env
    put_file(project.id, "data/input.csv")

    resolved = resolve_workdir_file(project.id, "data/input.csv")

    assert resolved == project_dir(project.id) / "data" / "input.csv"
    assert resolved.is_file()


def test_resolve_rejects_parent_traversal(store_env) -> None:
    _db, _user, project = store_env
    outside = project_dir(project.id).parent / "outside.txt"
    outside.write_bytes(b"secret")

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project.id, "../outside.txt")


def test_resolve_rejects_absolute_paths(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project.id, "/etc/passwd")


def test_resolve_rejects_symlink_escape(store_env, tmp_path: Path) -> None:
    _db, _user, project = store_env
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"secret")
    (project_dir(project.id) / "link.txt").symlink_to(secret)

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project.id, "link.txt")


def test_resolve_rejects_dot_prefixed_segments(store_env) -> None:
    _db, _user, project = store_env
    put_file(project.id, ".git/config")

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project.id, ".git/config")


def test_resolve_missing_file_raises(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project.id, "data/nope.csv")


# --- listing --------------------------------------------------------------


def test_list_returns_sorted_relative_paths_with_sizes(store_env) -> None:
    _db, _user, project = store_env
    put_file(project.id, "config.yaml", b"cfg")
    put_file(project.id, "data/deep/b.csv", b"abcd")
    put_file(project.id, "data/a.csv", b"ab")

    entries = list_workdir(project.id)

    assert entries == [
        WorkdirEntry("config.yaml", 3),
        WorkdirEntry("data/a.csv", 2),
        WorkdirEntry("data/deep/b.csv", 4),
    ]


def test_list_skips_dot_prefixed_segments(store_env) -> None:
    _db, _user, project = store_env
    put_file(project.id, ".git/config")
    put_file(project.id, ".snakemake/log.txt")
    put_file(project.id, "data/.hidden")
    put_file(project.id, "data/kept.csv")

    entries = list_workdir(project.id)

    assert [e.path for e in entries] == ["data/kept.csv"]


def test_list_of_a_missing_workdir_is_empty(app_factory) -> None:
    app_factory()

    assert list_workdir(uuid.uuid4()) == []


# --- writing --------------------------------------------------------------


def test_write_creates_parents_and_reports_the_entry(store_env) -> None:
    _db, _user, project = store_env

    entry = write_workdir_file(
        project.id, "data/sub/new.txt", [b"ab", b"cd"], max_bytes=100
    )

    assert entry == WorkdirEntry("data/sub/new.txt", 4)
    written = project_dir(project.id) / "data" / "sub" / "new.txt"
    assert written.read_bytes() == b"abcd"


def test_write_refuses_the_networks_dir(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(ValueError, match="networks"):
        write_workdir_file(project.id, "networks/n.nc", [b"x"], max_bytes=100)


def test_write_refuses_escapes(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(InvalidPathError):
        write_workdir_file(project.id, "../evil.txt", [b"x"], max_bytes=100)


def test_write_over_the_limit_raises_and_leaves_no_file(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(ValueError, match="too large"):
        write_workdir_file(project.id, "data/big.bin", [b"x" * 6], max_bytes=5)

    assert not (project_dir(project.id) / "data" / "big.bin").exists()


# --- promotion ------------------------------------------------------------


@pytest.fixture
def promote_env(store_env, nc_file: Path):
    """A store with a run output .nc placed inside the workdir."""
    db, user, project = store_env
    source = project_dir(project.id) / "results" / "net.nc"
    source.parent.mkdir(parents=True)
    shutil.copy(nc_file, source)
    return db, user, project, source


def test_promotion_creates_a_network_under_the_project_tree(promote_env) -> None:
    db, user, project, source = promote_env

    result = promote_network(db, project, "results/net.nc", user)

    network = result.network
    assert Path(network.file_path).parent == project_dir(project.id) / "networks"
    assert Path(network.file_path).exists()
    assert result.created_path == Path(network.file_path)
    assert network.project_id == project.id
    assert network.source_path == "results/net.nc"
    assert network.filename == "net.nc"
    assert source.exists()


def test_promotion_rejects_non_nc_files(promote_env) -> None:
    db, user, project, _source = promote_env
    put_file(project.id, "results/notes.txt")

    with pytest.raises(ValueError, match="\\.nc"):
        promote_network(db, project, "results/notes.txt", user)


def test_repromotion_dedups_on_content(promote_env) -> None:
    db, user, project, _source = promote_env

    first = promote_network(db, project, "results/net.nc", user)
    second = promote_network(db, project, "results/net.nc", user)

    assert second.network.id == first.network.id
    assert second.created_path is None
    assert first.created_path.exists()


def test_promotion_with_a_run_links_source_run_id(promote_env) -> None:
    db, user, project, _source = promote_env
    run = Run(
        job_id=uuid.uuid4(),
        user_id=user.id,
        project_id=project.id,
        workflow="https://example.com/wf",
        visibility=Visibility.PRIVATE,
    )
    db.add(run)
    db.commit()

    result = promote_network(db, project, "results/net.nc", user, run=run)

    assert result.network.source_run_id == run.job_id


# --- wiring ---------------------------------------------------------------


def test_create_project_route_makes_the_workdir_tree(app_factory) -> None:
    app = app_factory((projects_router, "/projects"))
    client = TestClient(app)

    response = client.post("/projects/", json={"name": "fresh"})

    assert response.status_code == 201
    root = project_dir(uuid.UUID(response.json()["id"]))
    assert (root / "data").is_dir()
    assert (root / "networks").is_dir()


def test_cascade_delete_removes_the_workdir(promote_env) -> None:
    db, user, project, _source = promote_env
    promote_network(db, project, "results/net.nc", user)
    db.commit()

    delete_project_cascade(project, db)

    assert not project_dir(project.id).exists()


def test_deleting_a_promoted_network_unlinks_its_file(promote_env) -> None:
    db, user, project, _source = promote_env
    result = promote_network(db, project, "results/net.nc", user)
    db.commit()
    file_path = Path(result.network.file_path)

    delete_network_and_file(result.network, db)

    assert not file_path.exists()
