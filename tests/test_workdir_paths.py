"""The project root, app dir, sessions, bundle runs and the wiring around them."""

import json
import shutil
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import Project, ProjectRole
from pypsa_app.backend.services.networks.store import convert_project_source
from pypsa_app.backend.services.projects.project import delete_project_cascade
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.networks import upload_listing_rel
from pypsa_app.backend.workdir.paths import (
    MANIFEST_NAME,
    SESSION_RUNS_DIR,
    WorkflowNotReadyError,
    app_dir,
    bundle_run_dir,
    bundle_run_file,
    bundle_run_key,
    bundle_run_reldir,
    bundle_run_relfile,
    create_session_dir,
    delete_project_dir,
    ensure_app_dir,
    exclude_app_dir,
    next_bundle_run_index,
    project_dir,
    read_project_identity,
    session_dir,
    session_file_path,
    snakemake_cache_dir,
    write_project_identity,
)
from runner.caching import SNAKEMAKE_CACHE_DIRNAME
from tests.helpers.git import mark_checkout
from tests.helpers.users import editor_access
from tests.helpers.workdir import (
    put_file,
)


def _detached(**kwargs) -> Project:
    """A Project that was never persisted, enough for pure path math."""
    return Project(id=uuid.uuid4(), name="p", **kwargs)


# --- resolution -----------------------------------------------------------


def test_project_dir_is_keyed_under_projects_path(app_factory) -> None:
    app_factory()
    project = _detached()

    path = project_dir(project)

    assert path == settings.projects_path / str(project.id)
    assert not path.exists()


def test_project_dir_is_the_registered_path_when_set(app_factory, tmp_path) -> None:
    app_factory()
    project = _detached(path=str(tmp_path / "elsewhere" / "wf"))

    assert project_dir(project) == tmp_path / "elsewhere" / "wf"


def test_explicit_projects_root_wins(app_factory, tmp_path: Path) -> None:
    app_factory(projects_root=str(tmp_path / "proot"))

    assert settings.projects_path == tmp_path / "proot"


def test_snakemake_cache_dir_is_under_projects_path(app_factory) -> None:
    app_factory()

    path = snakemake_cache_dir()

    assert path == settings.projects_path / SNAKEMAKE_CACHE_DIRNAME
    assert not path.exists()


def test_snakemake_cache_dir_follows_an_explicit_projects_root(
    app_factory, tmp_path: Path
) -> None:
    app_factory(projects_root=str(tmp_path / "proot"))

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
    app_factory,
) -> None:
    app_factory()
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


# --- bundle runs -------------------------------------------------------------


def test_bundle_run_reldir_renders_the_posix_relpath() -> None:
    sid = uuid.uuid4()

    assert bundle_run_reldir(sid, 3) == f".pypsa-app/sessions/{sid}/runs/3"


def test_bundle_run_dir_creates_it_under_the_session(store_env) -> None:
    _db, _user, project = store_env
    sid = uuid.uuid4()

    path = bundle_run_dir(project, sid, 1)

    assert path == session_dir(project, sid) / SESSION_RUNS_DIR / "1"
    assert path.is_dir()


def test_bundle_run_dir_refuses_a_checkout_less_provisioned_project(
    app_factory,
) -> None:
    app_factory()
    with new_session() as db:
        project = Project(name="p")
        db.add(project)
        db.commit()
        db.refresh(project)

        with pytest.raises(WorkflowNotReadyError):
            bundle_run_dir(project, uuid.uuid4(), 1)


def test_next_bundle_run_index_is_one_when_none_exist(store_env) -> None:
    _db, _user, project = store_env
    sid = uuid.uuid4()

    assert next_bundle_run_index(project, sid) == 1


def test_next_bundle_run_index_is_max_plus_one_with_gaps(store_env) -> None:
    _db, _user, project = store_env
    sid = uuid.uuid4()
    bundle_run_dir(project, sid, 1)
    bundle_run_dir(project, sid, 4)

    assert next_bundle_run_index(project, sid) == 5


# --- wiring ---------------------------------------------------------------


def test_create_project_route_leaves_only_the_app_dir(app_factory) -> None:
    app = app_factory((projects_router, "/projects"))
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
    convert_project_source(project, "results/net.nc")
    db.commit()
    workdir = project_dir(project)

    await delete_project_cascade(db, editor_access(project, role=ProjectRole.OWNER))

    assert not workdir.exists()


def test_delete_project_dir_leaves_a_registered_directory_in_place(
    registered_env,
) -> None:
    _db, _user, project = registered_env
    ensure_app_dir(project)
    put_file(project, "Snakefile")

    delete_project_dir(project)

    assert (Path(project.path) / "Snakefile").exists()
    assert (Path(project.path) / ".pypsa-app" / "project.json").exists()


async def test_cascade_delete_keeps_a_registered_directory(
    registered_env, nc_file: Path
) -> None:
    db, _user, project = registered_env
    ensure_app_dir(project)
    source = Path(project.path) / "results" / "net.nc"
    source.parent.mkdir(parents=True)
    shutil.copy(nc_file, source)
    convert_project_source(project, "results/net.nc")
    promoted = Path(project.path) / "results" / "net.record"
    db.commit()
    owned = Path(project.path)

    await delete_project_cascade(db, editor_access(project, role=ProjectRole.OWNER))

    assert owned.is_dir()  # noqa: ASYNC240 single cheap local-FS stat
    assert source.exists()
    assert (owned / ".pypsa-app" / "project.json").exists()
    # A file inside the user's directory is never unlinked, only forgotten.
    assert promoted.exists()


# --- identity, session files and bundle-run names ---------------------------

_SESSION_ID = "4c19e684-951b-46d0-8832-9393ce8ccf59"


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


@pytest.mark.parametrize("name", ["../x", "a/b", ".hidden"])
def test_session_file_path_refuses_a_name_that_could_leave_the_session(
    store_env, name: str
) -> None:
    _db, _user, project = store_env

    with pytest.raises(UnprocessableError):
        session_file_path(project, uuid.UUID(_SESSION_ID), name)


def test_session_file_path_refuses_an_empty_name(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(UnprocessableError):
        session_file_path(project, uuid.UUID(_SESSION_ID), "")


def test_session_file_path_accepts_a_name_with_inner_dots(store_env) -> None:
    _db, _user, project = store_env
    sid = uuid.UUID(_SESSION_ID)

    assert session_file_path(project, sid, "a..b.md") == (
        session_dir(project, sid) / "a..b.md"
    )


def test_session_file_path_is_directly_under_the_session_dir(store_env) -> None:
    _db, _user, project = store_env
    sid = uuid.UUID(_SESSION_ID)

    assert session_file_path(project, sid, "notes.md") == (
        session_dir(project, sid) / "notes.md"
    )


def test_bundle_run_relfile_is_session_relative() -> None:
    assert bundle_run_relfile(3, MANIFEST_NAME) == "runs/3/manifest.json"


def test_bundle_run_file_is_a_name_in_the_run_dir(store_env) -> None:
    _db, _user, project = store_env
    sid = uuid.UUID(_SESSION_ID)

    path = bundle_run_file(project, sid, 2, MANIFEST_NAME)

    assert path == bundle_run_dir(project, sid, 2) / "manifest.json"


@pytest.mark.parametrize(
    ("configfile", "expected"),
    [
        (f".pypsa-app/sessions/{_SESSION_ID}/runs/7/config.yaml", 7),
        (f".pypsa-app/sessions/{_SESSION_ID}/runs/1/config.yaml", 1),
        ("config/test/config.validator.yaml", None),
        (f".pypsa-app/sessions/{_SESSION_ID}/runs/abc/config.yaml", None),
        (f".pypsa-app/sessions/{_SESSION_ID}/runs/7/config.yml", None),
        (f"other/sessions/{_SESSION_ID}/runs/7/config.yaml", None),
    ],
)
def test_bundle_run_key_reads_the_run_index_of_a_configfile(
    configfile: str, expected: int | None
) -> None:
    assert bundle_run_key(configfile) == expected


def test_upload_listing_rel_is_a_name_in_the_uploads_folder() -> None:
    assert upload_listing_rel("grid.nc") == "networks/grid.nc"
