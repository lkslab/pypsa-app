"""The project root, app dir, sessions, bundle runs and the wiring around them."""

import json
import shutil
import uuid
from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, ProjectRole
from pypsa_app.backend.services.networks.reconcile import reconcile
from pypsa_app.backend.services.projects.delete import delete_project
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.networks import upload_listing_rel
from pypsa_app.backend.workdir.paths import (
    SESSION_RUNS_DIR,
    WorkflowNotReadyError,
    app_dir,
    create_session_dir,
    delete_project_files,
    ensure_app_dir,
    exclude_app_dir,
    project_dir,
    read_project_identity,
    session_dir,
    snakemake_cache_dir,
    snapshot_marker,
    study_run_config_file,
    study_run_configfile,
    write_project_identity,
)
from runner.plugin.pypsa_app_snapshot.rules import is_excluded
from runner.sitetier import SNAKEMAKE_CACHE_DIRNAME
from tests.support.git import mark_checkout
from tests.support.settings import settings_override
from tests.support.users import editor_access
from tests.support.workdir import (
    put_file,
)


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((projects_router, "/projects"),)


def _detached(**kwargs) -> Project:
    """A Project that was never persisted, enough for pure path math."""
    return Project(id=uuid.uuid4(), name="p", **kwargs)


# --- resolution -----------------------------------------------------------


def test_project_dir_is_keyed_under_projects_path(engine_db) -> None:
    project = _detached()

    path = project_dir(project)

    assert path == settings.projects_path / str(project.id)
    assert not path.exists()


def test_project_dir_is_the_registered_path_when_set(engine_db, tmp_path) -> None:
    project = _detached(path=str(tmp_path / "elsewhere" / "wf"))

    assert project_dir(project) == tmp_path / "elsewhere" / "wf"


def test_explicit_projects_root_wins(engine_db, tmp_path: Path) -> None:
    settings_override(projects_root=str(tmp_path / "proot"), mode="server")

    assert settings.projects_path == tmp_path / "proot"


def test_snakemake_cache_dir_is_under_projects_path(engine_db) -> None:

    path = snakemake_cache_dir()

    assert path == settings.projects_path / SNAKEMAKE_CACHE_DIRNAME
    assert not path.exists()


def test_snakemake_cache_dir_follows_an_explicit_projects_root(
    engine_db, tmp_path: Path
) -> None:
    settings_override(projects_root=str(tmp_path / "proot"), mode="server")

    assert snakemake_cache_dir() == tmp_path / "proot" / SNAKEMAKE_CACHE_DIRNAME


def test_app_dir_is_dot_hidden_inside_the_workdir(store_env) -> None:
    _db, _user, project = store_env

    assert app_dir(project) == project_dir(project) / ".pypsa-app"
    assert not app_dir(project).exists()


def test_ensure_app_dir_writes_the_project_identity(store_env) -> None:
    _db, _user, project = store_env

    path = ensure_app_dir(project)

    assert path == app_dir(project)
    assert json.loads((path / "project.json").read_text()) == {
        "project_id": str(project.id)
    }


def test_ensure_app_dir_leaves_an_existing_identity_alone(store_env) -> None:
    _db, _user, project = store_env
    ensure_app_dir(project)
    (app_dir(project) / "project.json").write_text('{"project_id": "kept"}')

    ensure_app_dir(project)

    assert json.loads((app_dir(project) / "project.json").read_text()) == {
        "project_id": "kept"
    }


def test_ensure_app_dir_stamps_a_registered_directory(registered_env) -> None:
    _db, _user, project = registered_env

    path = ensure_app_dir(project)

    assert path == Path(project.path) / ".pypsa-app"
    assert json.loads((path / "project.json").read_text()) == {
        "project_id": str(project.id)
    }


def test_exclude_app_dir_hides_the_app_dir_and_script_temp_files(
    tmp_path: Path,
) -> None:
    mark_checkout(tmp_path)

    exclude_app_dir(tmp_path)

    lines = (tmp_path / ".git" / "info" / "exclude").read_text().splitlines()
    assert ".pypsa-app/" in lines
    assert ".script-*" in lines


def test_exclude_app_dir_is_idempotent(tmp_path: Path) -> None:
    mark_checkout(tmp_path)

    exclude_app_dir(tmp_path)
    exclude_app_dir(tmp_path)

    lines = (tmp_path / ".git" / "info" / "exclude").read_text().splitlines()
    assert lines.count(".pypsa-app/") == 1
    assert lines.count(".script-*") == 1


# --- sessions ---------------------------------------------------------------


def test_snapshot_marker_lies_under_a_path_snapshots_leave_out(
    tmp_path: Path,
) -> None:
    rel = snapshot_marker(tmp_path).relative_to(tmp_path).as_posix()
    assert rel == ".pypsa-app/state/snapshot.json"
    assert is_excluded(rel)


def test_session_dir_sits_under_the_app_dir(store_env) -> None:
    _db, _user, project = store_env
    sid = uuid.uuid4()

    path = session_dir(project, sid)

    assert path == app_dir(project) / "sessions" / str(sid)
    assert not path.exists()


def test_create_session_dir_creates_it(store_env) -> None:
    _db, _user, project = store_env
    sid = uuid.uuid4()

    path = create_session_dir(project, sid)

    assert path == session_dir(project, sid)
    assert path.is_dir()
    assert (app_dir(project) / "project.json").exists()


def test_create_session_dir_needs_no_checkout_for_a_provisioned_project(
    engine_db,
) -> None:
    with new_session() as db:
        project = Project(name="p")
        db.add(project)
        db.commit()
        db.refresh(project)

        path = create_session_dir(project, uuid.uuid4())

        assert path.is_dir()
        assert not (project_dir(project) / ".git").exists()


def test_create_session_dir_works_on_a_registered_directory(registered_env) -> None:
    _db, _user, project = registered_env
    sid = uuid.uuid4()

    path = create_session_dir(project, sid)

    assert path == Path(project.path) / ".pypsa-app" / "sessions" / str(sid)
    assert path.is_dir()


# --- study runs --------------------------------------------------------------


def test_study_run_configfile_renders_the_posix_relpath() -> None:
    sid, rid = uuid.uuid4(), uuid.uuid4()

    assert (
        study_run_configfile(sid, rid)
        == f".pypsa-app/sessions/{sid}/runs/{rid}/config.yaml"
    )


def test_study_run_config_file_creates_the_run_dir_under_the_session(
    store_env,
) -> None:
    _db, _user, project = store_env
    sid, rid = uuid.uuid4(), uuid.uuid4()

    path = study_run_config_file(project, sid, rid)

    assert (
        path == session_dir(project, sid) / SESSION_RUNS_DIR / str(rid) / "config.yaml"
    )
    assert path.parent.is_dir()
    assert not path.exists()


def test_study_run_config_file_matches_the_configfile_relpath(store_env) -> None:
    _db, _user, project = store_env
    sid, rid = uuid.uuid4(), uuid.uuid4()

    path = study_run_config_file(project, sid, rid)

    assert path == project_dir(project) / study_run_configfile(sid, rid)


def test_study_run_config_file_refuses_a_checkout_less_provisioned_project(
    engine_db,
) -> None:
    with new_session() as db:
        project = Project(name="p")
        db.add(project)
        db.commit()
        db.refresh(project)

        with pytest.raises(WorkflowNotReadyError):
            study_run_config_file(project, uuid.uuid4(), uuid.uuid4())


# --- wiring ---------------------------------------------------------------


def test_create_project_route_leaves_only_the_app_dir(app: FastAPI) -> None:
    client = TestClient(app)

    response = client.post("/projects/", json={"name": "fresh"})

    assert response.status_code == 201
    project_id = response.json()["id"]
    workdir = settings.projects_path / project_id
    # The app-owned container exists the moment the row does, no clone needed.
    assert (workdir / ".pypsa-app" / "project.json").is_file()
    # But no workflow content yet, the clone still needs an empty-of-repo target.
    assert not (workdir / ".git").exists()


async def test_cascade_delete_removes_the_workdir(nc_workdir_env) -> None:
    db, _user, project, _source = nc_workdir_env
    reconcile(project, quiet=True)
    db.commit()
    workdir = project_dir(project)

    await delete_project(
        db,
        editor_access(project, role=ProjectRole.OWNER),
        add_task=lambda *_a, **_k: None,
    )

    assert not workdir.exists()


def test_delete_project_files_leaves_a_registered_directory_in_place(
    registered_env,
) -> None:
    _db, _user, project = registered_env
    ensure_app_dir(project)
    put_file(project, "Snakefile")

    delete_project_files(Path(project.path), registered=True)

    assert (Path(project.path) / "Snakefile").exists()
    assert not (Path(project.path) / ".pypsa-app").exists()


async def test_cascade_delete_keeps_a_registered_directory(
    registered_env, nc_file: Path
) -> None:
    db, _user, project = registered_env
    ensure_app_dir(project)
    source = Path(project.path) / "results" / "net.nc"
    source.parent.mkdir(parents=True)
    shutil.copy(nc_file, source)
    reconcile(project, quiet=True)
    promoted = Path(project.path) / "results" / "net.record"
    db.commit()
    owned = Path(project.path)

    await delete_project(
        db,
        editor_access(project, role=ProjectRole.OWNER),
        add_task=lambda *_a, **_k: None,
    )

    assert owned.is_dir()  # noqa: ASYNC240 single cheap local-FS stat
    assert source.exists()
    assert not (owned / ".pypsa-app" / "project.json").exists()
    # A file inside the user's directory is never unlinked, only forgotten.
    assert promoted.exists()


# --- identity ----------------------------------------------------------------


def test_read_project_identity_round_trips_write_project_identity(store_env) -> None:
    _db, _user, project = store_env

    write_project_identity(project)

    assert read_project_identity(project_dir(project)) == project.id


def test_write_project_identity_overwrites_a_stale_id(store_env) -> None:
    _db, _user, project = store_env
    ensure_app_dir(project)
    stale_id = uuid.uuid4()
    (app_dir(project) / "project.json").write_text(
        json.dumps({"project_id": str(stale_id)})
    )
    assert read_project_identity(project_dir(project)) == stale_id

    write_project_identity(project)

    assert read_project_identity(project_dir(project)) == project.id


def test_read_project_identity_is_none_without_a_well_formed_file(
    tmp_path: Path,
) -> None:
    assert read_project_identity(tmp_path) is None
    (tmp_path / ".pypsa-app").mkdir()
    (tmp_path / ".pypsa-app" / "project.json").write_text('{"project_id": "nope"}')
    assert read_project_identity(tmp_path) is None


def test_upload_listing_rel_is_a_name_in_the_uploads_folder() -> None:
    assert upload_listing_rel("grid.nc") == "networks/grid.nc"
