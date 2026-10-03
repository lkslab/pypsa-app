"""The project workdir store, unit level.

The store owns every workdir path decision. Covers key-based resolution and its
escape guards, the dotfile-hiding listing, the size-limited write, the app-owned
.pypsa-app/ dir, promotion of run outputs into Network rows, and the
create/delete wiring around it.
"""

import json
import os
import shutil
import stat
import uuid
from datetime import datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import PayloadTooLargeError, UnsupportedSourceError
from pypsa_app.backend.models import Project, Run, RunStatus, User
from pypsa_app.backend.services.networks.guest_stat import guest_symlink_target
from pypsa_app.backend.services.networks.queries import delete_network_and_record
from pypsa_app.backend.services.projects.project import delete_project_cascade
from pypsa_app.backend.services.projects.workdir import (
    SNAKEMAKE_CACHE_DIR,
    RunInProgressError,
    WorkdirEntry,
    WorkflowNotReadyError,
    app_dir,
    create_session_dir,
    delete_project_dir,
    ensure_app_dir,
    exclude_app_dir,
    list_workdir,
    live_run,
    next_submission_index,
    project_dir,
    promote_network,
    require_workdir_writable,
    resolve_workdir_file,
    session_dir,
    snakemake_cache_dir,
    submission_dir,
    submission_file_relpath,
    submission_reldir,
    under_projects_root,
    write_workdir_file,
)
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import InvalidPathError
from tests.helpers.git import mark_checkout
from tests.helpers.xattr import plant_guest_stat


@pytest.fixture
def store_env(app_factory):
    """An app, its admin user, and a project whose workflow is materialized."""
    app_factory()
    with new_session() as db:
        user = db.scalars(sa.select(User)).one()
        project = Project(name="p", workflow_sha="a" * 40)
        db.add(project)
        db.commit()
        db.refresh(project)
        materialize(project)
        yield db, user, project


@pytest.fixture
def registered_env(app_factory, tmp_path: Path):
    """A project registered on a directory the user owns, outside projects_path."""
    app_factory()
    owned = tmp_path / "my-workflow"
    mark_checkout(owned)
    with new_session() as db:
        user = db.scalars(sa.select(User)).one()
        project = Project(
            name="registered",
            path=str(owned),
        )
        db.add(project)
        db.commit()
        db.refresh(project)
        yield db, user, project


def materialize(project: Project) -> Path:
    """What a clone leaves behind, as far as the store cares: a .git marker."""
    root = project_dir(project)
    mark_checkout(root)
    return root


def put_file(project: Project, rel_path: str, data: bytes = b"x") -> Path:
    path = project_dir(project) / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def put_cache_file(rel_path: str, data: bytes = b"cached bytes") -> Path:
    """A file under the shared snakemake cache, as if snakemake had moved it there."""
    path = snakemake_cache_dir() / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def link_cached_output(project: Project, rel_path: str, cache_file: Path) -> Path:
    """A symlink in the workdir at rel_path, as snakemake leaves behind a cache hit."""
    link = project_dir(project) / rel_path
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(cache_file)
    return link


def pseudo_link(project: Project, rel_path: str, target: str) -> Path:
    """A guest-written pseudo-symlink in the workdir, a regular file whose
    xattr says S_ISLNK, holding `target` as its text, as a run microVM's file
    layer leaves behind a guest-created symlink.

    Skips the calling test outright where xattrs aren't available at all (the
    Darwin dev host has no `os.setxattr`) or where the filesystem under
    `tmp_path` rejects them (`OSError(ENOTSUP)`).
    """
    path = project_dir(project) / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(target)
    plant_guest_stat(path, uid=os.getuid(), gid=os.getgid(), mode=stat.S_IFLNK | 0o777)
    return path


def pseudo_link_with_nul_target(project: Project, rel_path: str) -> Path:
    """A pseudo-symlink whose raw target text carries an embedded NUL byte.

    `guest_symlink_target` decodes this to `None` (`_decode_symlink_target`
    refuses to hand back an undecodable target), even though the xattr's mode
    still says `S_ISLNK` — the gap `write_workdir_file`'s pre-write unlink
    check must not miss.
    """
    path = project_dir(project) / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"results/\x00nope.txt")
    plant_guest_stat(path, uid=os.getuid(), gid=os.getgid(), mode=stat.S_IFLNK | 0o777)
    return path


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


def test_under_projects_root_is_true_for_a_provisioned_project(app_factory) -> None:
    app_factory()
    project = _detached()

    assert under_projects_root(project_dir(project)) is True


def test_under_projects_root_is_false_for_a_registered_path_outside_it(
    app_factory, tmp_path: Path
) -> None:
    app_factory()
    project = _detached(path=str(tmp_path / "elsewhere" / "wf"))

    assert under_projects_root(project_dir(project)) is False


def test_snakemake_cache_dir_is_under_projects_path(app_factory) -> None:
    app_factory()

    path = snakemake_cache_dir()

    assert path == settings.projects_path / SNAKEMAKE_CACHE_DIR
    assert not path.exists()


def test_snakemake_cache_dir_follows_an_explicit_projects_root(
    app_factory, tmp_path: Path
) -> None:
    app_factory(projects_root=str(tmp_path / "proot"))

    assert snakemake_cache_dir() == tmp_path / "proot" / SNAKEMAKE_CACHE_DIR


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


def test_app_dir_stays_out_of_the_listing_and_resolution(store_env) -> None:
    _db, _user, project = store_env
    ensure_app_dir(project)
    put_file(project, "Snakefile")

    assert [e.path for e in list_workdir(project)] == ["Snakefile"]
    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project, ".pypsa-app/project.json")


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


def test_resolve_returns_the_file_inside_the_workdir(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, "data/input.csv")

    resolved = resolve_workdir_file(project, "data/input.csv")

    assert resolved == project_dir(project) / "data" / "input.csv"
    assert resolved.is_file()


def test_resolve_reads_inside_a_registered_directory(registered_env) -> None:
    _db, _user, project = registered_env
    put_file(project, "config/config.yaml", b"scenario: base\n")

    resolved = resolve_workdir_file(project, "config/config.yaml")

    assert resolved == Path(project.path) / "config" / "config.yaml"
    assert resolved.read_bytes() == b"scenario: base\n"


def test_resolve_rejects_parent_traversal(store_env) -> None:
    _db, _user, project = store_env
    outside = project_dir(project).parent / "outside.txt"
    outside.write_bytes(b"secret")

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project, "../outside.txt")


def test_resolve_rejects_parent_traversal_out_of_a_registered_dir(
    registered_env,
) -> None:
    _db, _user, project = registered_env
    outside = Path(project.path).parent / "outside.txt"
    outside.write_bytes(b"secret")

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project, "../outside.txt")


def test_resolve_rejects_absolute_paths(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project, "/etc/passwd")


def test_resolve_rejects_symlink_escape(store_env, tmp_path: Path) -> None:
    _db, _user, project = store_env
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"secret")
    (project_dir(project) / "link.txt").symlink_to(secret)

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project, "link.txt")


def test_resolve_rejects_dot_prefixed_segments(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, ".git/config")

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project, ".git/config")


def test_resolve_follows_a_cached_output_symlink(store_env) -> None:
    """A cache hit resolves and reads the cached bytes, and lists as a file
    with the cached size.
    """
    _db, _user, project = store_env
    cache_file = put_cache_file("output-cache/abc123")
    link_cached_output(project, "results/shared.txt", cache_file)

    resolved = resolve_workdir_file(project, "results/shared.txt")

    assert resolved.read_bytes() == b"cached bytes"
    assert list_workdir(project, "results") == [
        WorkdirEntry("shared.txt", "results/shared.txt", "file", len(b"cached bytes"))
    ]


def test_resolve_follows_a_cached_output_symlink_in_a_registered_directory(
    registered_env,
) -> None:
    _db, _user, project = registered_env
    cache_file = put_cache_file("output-cache/abc123")
    link_cached_output(project, "results/shared.txt", cache_file)

    resolved = resolve_workdir_file(project, "results/shared.txt")

    assert resolved.read_bytes() == b"cached bytes"


def test_resolve_rejects_a_dot_prefixed_key_even_into_the_cache(store_env) -> None:
    _db, _user, project = store_env
    cache_file = put_cache_file("output-cache/abc123")
    link_cached_output(project, ".pypsa-app/x", cache_file)

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project, ".pypsa-app/x")


def test_list_of_a_cache_directory_symlink_lists_its_children(store_env) -> None:
    """A `directory()` cache hit restores as a symlink whose resolved target
    is a directory. Listing it must key children on the request path, not
    the resolved (out-of-root) target, and never raise a bare ValueError.
    """
    _db, _user, project = store_env
    cache_dir = snakemake_cache_dir() / "output-cache" / "bundle-hash"
    cache_dir.mkdir(parents=True)
    (cache_dir / "part1.csv").write_bytes(b"ab")
    link_cached_output(project, "results/bundle", cache_dir)

    entries = list_workdir(project, "results/bundle")

    assert entries == [WorkdirEntry("part1.csv", "results/bundle/part1.csv", "file", 2)]


def test_resolve_returns_the_resolved_cache_target_not_the_link(store_env) -> None:
    """TOCTOU guard. The returned path is the cache target itself, not the
    still-live symlink, so a later open cannot be retargeted by flipping the
    link after this check has already run.
    """
    _db, _user, project = store_env
    cache_file = put_cache_file("output-cache/abc123")
    link = link_cached_output(project, "results/shared.txt", cache_file)

    resolved = resolve_workdir_file(project, "results/shared.txt")

    assert resolved == cache_file.resolve()
    assert resolved != link
    assert not resolved.is_symlink()


def test_resolve_rejects_a_symlink_aliasing_the_hidden_tree(store_env) -> None:
    """A symlink whose own key carries no dot segment but whose target does
    (an alias committed inside a cloned workflow repo) must not expose the
    dot-hidden app tree.
    """
    _db, _user, project = store_env
    ensure_app_dir(project)

    (project_dir(project) / "alias").symlink_to(app_dir(project))

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project, "alias/project.json")


def test_list_rejects_a_symlink_aliasing_the_hidden_tree(store_env) -> None:
    _db, _user, project = store_env
    ensure_app_dir(project)

    (project_dir(project) / "alias").symlink_to(app_dir(project))

    with pytest.raises(InvalidPathError):
        list_workdir(project, "alias")


def test_resolve_rejects_a_symlink_reading_the_workdirs_git_config(store_env) -> None:
    """A symlink can alias `.git/config` directly, which can carry a
    credentialed clone URL, without any dot segment in its own key.
    """
    _db, _user, project = store_env
    put_file(project, ".git/config", b"[remote]\nurl = https://user:pw@host/repo\n")
    (project_dir(project) / "leaf.json").symlink_to(
        project_dir(project) / ".git" / "config"
    )

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project, "leaf.json")


def test_resolve_missing_file_raises(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project, "data/nope.csv")


# --- pseudo-symlinks (guest-written, xattr-carrying regular files) ---------


def test_resolve_follows_a_pseudo_symlink_into_the_cache(store_env) -> None:
    """A run microVM records a guest symlink as a regular file carrying an
    xattr rather than a real symlink. It must resolve exactly like the real
    cache-hit symlink case.
    """
    _db, _user, project = store_env
    cache_file = put_cache_file("output-cache/abc123")
    pseudo_link(project, "results/shared.txt", str(cache_file))

    resolved = resolve_workdir_file(project, "results/shared.txt")

    assert resolved == cache_file.resolve()
    assert resolved.read_bytes() == b"cached bytes"


def test_resolve_follows_a_relative_pseudo_symlink_into_a_sibling_file(
    store_env,
) -> None:
    _db, _user, project = store_env
    put_file(project, "results/other.txt", b"sibling bytes")
    pseudo_link(project, "results/alias.txt", "other.txt")

    resolved = resolve_workdir_file(project, "results/alias.txt")

    assert resolved == project_dir(project) / "results" / "other.txt"
    assert resolved.read_bytes() == b"sibling bytes"


def test_resolve_rejects_a_pseudo_symlink_pointing_outside_both_containments(
    store_env,
) -> None:
    _db, _user, project = store_env
    pseudo_link(project, "leaf.txt", "/etc/passwd")

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project, "leaf.txt")


def test_resolve_rejects_a_pseudo_symlink_pointing_at_a_missing_target(
    store_env,
) -> None:
    _db, _user, project = store_env
    pseudo_link(project, "leaf.txt", "results/nope.txt")

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project, "leaf.txt")


def test_resolve_rejects_a_pseudo_symlink_aliasing_the_hidden_tree(
    store_env,
) -> None:
    _db, _user, project = store_env
    ensure_app_dir(project)
    pseudo_link(project, "sub/alias.json", "../.pypsa-app/project.json")

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project, "sub/alias.json")


def test_list_shows_a_pseudo_symlinks_target_size(store_env) -> None:
    _db, _user, project = store_env
    cache_file = put_cache_file("output-cache/abc123")
    pseudo_link(project, "results/shared.txt", str(cache_file))

    assert list_workdir(project, "results") == [
        WorkdirEntry("shared.txt", "results/shared.txt", "file", len(b"cached bytes"))
    ]


def test_list_shows_zero_size_for_a_pseudo_symlink_with_a_missing_target(
    store_env,
) -> None:
    _db, _user, project = store_env
    pseudo_link(project, "results/dangling.txt", "results/nope.txt")

    assert list_workdir(project, "results") == [
        WorkdirEntry("dangling.txt", "results/dangling.txt", "file", 0)
    ]


def test_list_shows_zero_size_for_a_pseudo_symlink_outside_containment(
    store_env,
) -> None:
    """A listing must never become a metadata oracle. A guest-controlled
    target string pointing at a host path outside both the project root and
    the shared cache (here `/etc/passwd`) reports as size 0, not the real
    file's size or existence, the same as a missing target.
    """
    _db, _user, project = store_env
    pseudo_link(project, "results/escape.txt", "/etc/passwd")

    assert list_workdir(project, "results") == [
        WorkdirEntry("escape.txt", "results/escape.txt", "file", 0)
    ]


def test_resolve_rejects_a_pseudo_symlink_chain(store_env) -> None:
    """`_resolve_pseudo_symlink` follows exactly one hop: a pseudo-symlink
    whose target is itself another pseudo-symlink refuses like a dangling
    link, rather than serving the intermediate link's raw target text.
    """
    _db, _user, project = store_env
    put_file(project, "results/real.txt", b"real bytes")
    pseudo_link(project, "results/inner.txt", "real.txt")
    pseudo_link(project, "results/outer.txt", "inner.txt")

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project, "results/outer.txt")


def test_resolve_rejects_a_pseudo_symlink_pointing_at_a_directory(store_env) -> None:
    """A directory target 404s the same way a dangling link does, rather
    than serving the directory's own inode metadata as a file.
    """
    _db, _user, project = store_env
    (project_dir(project) / "results" / "adir").mkdir(parents=True)
    pseudo_link(project, "results/to_dir.txt", "adir")

    with pytest.raises(InvalidPathError):
        resolve_workdir_file(project, "results/to_dir.txt")


def test_list_shows_zero_size_for_a_pseudo_symlink_chain(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, "results/real.txt", b"real bytes")
    pseudo_link(project, "results/inner.txt", "real.txt")
    pseudo_link(project, "results/outer.txt", "inner.txt")

    entries = {e.name: e for e in list_workdir(project, "results")}

    assert entries["outer.txt"] == WorkdirEntry(
        "outer.txt", "results/outer.txt", "file", 0
    )


def test_list_shows_zero_size_for_a_pseudo_symlink_pointing_at_a_directory(
    store_env,
) -> None:
    _db, _user, project = store_env
    (project_dir(project) / "results" / "adir").mkdir(parents=True)
    pseudo_link(project, "results/to_dir.txt", "adir")

    entries = {e.name: e for e in list_workdir(project, "results")}

    assert entries["to_dir.txt"] == WorkdirEntry(
        "to_dir.txt", "results/to_dir.txt", "file", 0
    )


def test_write_over_a_nul_target_pseudo_symlink_unlinks_it_first(store_env) -> None:
    """A pseudo-symlink whose target text embeds a NUL byte fails to decode
    (`guest_symlink_target` returns `None`), but its xattr mode still says
    `S_ISLNK`. The pre-write unlink must key off that mode, or the upload
    writes through into a file still carrying the link xattr instead of
    replacing it.
    """
    db, _user, project = store_env
    pseudo_link_with_nul_target(project, "results/nul.txt")

    entry = write_workdir_file(
        db, project, "results/nul.txt", [b"new bytes"], max_bytes=100
    )

    assert entry == WorkdirEntry("nul.txt", "results/nul.txt", "file", 9)
    written = project_dir(project) / "results" / "nul.txt"
    assert written.read_bytes() == b"new bytes"
    assert guest_symlink_target(written) is None


def test_write_to_a_pseudo_symlink_replaces_it_without_touching_the_cache(
    store_env,
) -> None:
    db, _user, project = store_env
    cache_file = put_cache_file("output-cache/abc123")
    pseudo_link(project, "results/shared.txt", str(cache_file))

    entry = write_workdir_file(
        db, project, "results/shared.txt", [b"new bytes"], max_bytes=100
    )

    assert entry == WorkdirEntry("shared.txt", "results/shared.txt", "file", 9)
    assert cache_file.read_bytes() == b"cached bytes"
    written = project_dir(project) / "results" / "shared.txt"
    assert not written.is_symlink()
    assert written.read_bytes() == b"new bytes"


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


def test_submission_reldir_renders_the_posix_relpath() -> None:
    sid = uuid.uuid4()

    assert submission_reldir(sid, 3) == f".pypsa-app/sessions/{sid}/runs/3"


def test_submission_file_relpath_names_a_file_in_the_submission_dir() -> None:
    sid = uuid.uuid4()

    assert (
        submission_file_relpath(sid, 3, "scenarios.yaml")
        == f".pypsa-app/sessions/{sid}/runs/3/scenarios.yaml"
    )


def test_submission_dir_creates_it_under_the_session(store_env) -> None:
    _db, _user, project = store_env
    sid = uuid.uuid4()

    path = submission_dir(project, sid, 1)

    assert path.is_dir()
    assert path == session_dir(project, sid) / "runs" / "1"


def test_submission_dir_refuses_a_checkout_less_provisioned_project(
    app_factory,
) -> None:
    app_factory()
    with new_session() as db:
        project = Project(name="p")
        db.add(project)
        db.commit()
        db.refresh(project)

        with pytest.raises(WorkflowNotReadyError):
            submission_dir(project, uuid.uuid4(), 1)


def test_next_submission_index_is_one_when_none_exist(store_env) -> None:
    _db, _user, project = store_env
    sid = uuid.uuid4()

    assert next_submission_index(project, sid) == 1


def test_next_submission_index_is_max_plus_one_with_gaps(store_env) -> None:
    _db, _user, project = store_env
    sid = uuid.uuid4()
    submission_dir(project, sid, 1)
    submission_dir(project, sid, 4)

    assert next_submission_index(project, sid) == 5


# --- listing --------------------------------------------------------------


def test_list_root_puts_dirs_first_then_files_case_insensitive(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, "config.yaml", b"cfg")
    put_file(project, "Zeta.txt", b"ab")
    put_file(project, "Results/deep/b.csv", b"abcd")
    put_file(project, "data/a.csv", b"ab")

    entries = list_workdir(project)

    assert entries == [
        WorkdirEntry("data", "data", "dir", None),
        WorkdirEntry("Results", "Results", "dir", None),
        WorkdirEntry("config.yaml", "config.yaml", "file", 3),
        WorkdirEntry("Zeta.txt", "Zeta.txt", "file", 2),
    ]


def test_list_subdirectory_returns_direct_children_with_full_paths(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, "data/a.csv", b"ab")
    put_file(project, "data/deep/b.csv", b"abcd")

    entries = list_workdir(project, "data")

    assert entries == [
        WorkdirEntry("deep", "data/deep", "dir", None),
        WorkdirEntry("a.csv", "data/a.csv", "file", 2),
    ]


def test_list_skips_dot_prefixed_names(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, ".git/config")
    put_file(project, ".snakemake/log.txt")
    put_file(project, "data/.hidden")
    put_file(project, "data/kept.csv")

    assert [e.path for e in list_workdir(project)] == ["data"]
    assert [e.path for e in list_workdir(project, "data")] == ["data/kept.csv"]


def test_list_rejects_dot_segments_and_traversal(store_env) -> None:
    _db, _user, project = store_env
    ensure_app_dir(project)
    put_file(project, "data/kept.csv")

    with pytest.raises(InvalidPathError):
        list_workdir(project, "data/../.git")
    with pytest.raises(InvalidPathError):
        list_workdir(project, ".pypsa-app")


def test_list_of_a_file_raises(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, "config.yaml")

    with pytest.raises(InvalidPathError):
        list_workdir(project, "config.yaml")


def test_list_of_a_missing_subdirectory_raises(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(InvalidPathError):
        list_workdir(project, "nope")


def test_list_of_a_registered_directory_hides_dotfiles(registered_env) -> None:
    _db, _user, project = registered_env
    put_file(project, "Snakefile", b"rule all:\n")
    put_file(project, ".pypsa-app/project.json", b"{}")

    assert [e.path for e in list_workdir(project)] == ["Snakefile"]


def test_list_of_a_missing_workdir_is_empty(app_factory) -> None:
    app_factory()

    assert list_workdir(_detached()) == []


# --- writing --------------------------------------------------------------


def test_write_creates_parents_and_reports_the_entry(store_env) -> None:
    db, _user, project = store_env

    entry = write_workdir_file(
        db, project, "data/sub/new.txt", [b"ab", b"cd"], max_bytes=100
    )

    assert entry == WorkdirEntry("new.txt", "data/sub/new.txt", "file", 4)
    written = project_dir(project) / "data" / "sub" / "new.txt"
    assert written.read_bytes() == b"abcd"


def test_write_accepts_a_networks_key_as_repo_content(store_env) -> None:
    db, _user, project = store_env

    entry = write_workdir_file(db, project, "networks/n.nc", [b"x"], max_bytes=100)

    assert entry == WorkdirEntry("n.nc", "networks/n.nc", "file", 1)


def test_write_lands_in_a_registered_directory(registered_env) -> None:
    db, _user, project = registered_env

    entry = write_workdir_file(db, project, "data/new.txt", [b"abcd"], max_bytes=100)

    assert entry == WorkdirEntry("new.txt", "data/new.txt", "file", 4)
    assert (Path(project.path) / "data" / "new.txt").read_bytes() == b"abcd"


def test_write_before_the_clone_refuses(app_factory) -> None:
    app_factory()
    with new_session() as db:
        project = Project(name="p")
        db.add(project)
        db.commit()
        db.refresh(project)

        with pytest.raises(WorkflowNotReadyError):
            write_workdir_file(db, project, "config.yaml", [b"x"], max_bytes=100)

        # Nothing was created, so a later clone still finds an empty target.
        assert not project_dir(project).exists()


def test_write_refuses_escapes(store_env) -> None:
    db, _user, project = store_env

    with pytest.raises(InvalidPathError):
        write_workdir_file(db, project, "../evil.txt", [b"x"], max_bytes=100)


def test_write_to_a_cache_symlink_replaces_it_without_touching_the_cache(
    store_env,
) -> None:
    db, _user, project = store_env
    cache_file = put_cache_file("output-cache/abc123")
    link = link_cached_output(project, "results/shared.txt", cache_file)
    assert link.is_symlink()

    entry = write_workdir_file(
        db, project, "results/shared.txt", [b"new bytes"], max_bytes=100
    )

    assert entry == WorkdirEntry("shared.txt", "results/shared.txt", "file", 9)
    assert cache_file.read_bytes() == b"cached bytes"
    written = project_dir(project) / "results" / "shared.txt"
    assert not written.is_symlink()
    assert written.read_bytes() == b"new bytes"


def test_write_over_the_limit_raises_and_leaves_no_file(store_env) -> None:
    db, _user, project = store_env

    with pytest.raises(PayloadTooLargeError, match="too large"):
        write_workdir_file(db, project, "data/big.bin", [b"x" * 6], max_bytes=5)

    assert not (project_dir(project) / "data" / "big.bin").exists()


# --- promotion ------------------------------------------------------------


@pytest.fixture
def promote_env(store_env, nc_file: Path):
    """A store with a run output .nc placed inside the workdir."""
    db, user, project = store_env
    source = project_dir(project) / "results" / "net.nc"
    source.parent.mkdir(parents=True)
    shutil.copy(nc_file, source)
    return db, user, project, source


def test_promotion_creates_a_network_under_the_project_tree(promote_env) -> None:
    db, _user, project, source = promote_env

    network = promote_network(db, project, "results/net.nc")

    record = Path(network.record_path)
    assert record.parent == app_dir(project) / "networks"
    assert record.is_dir()
    assert record.name == str(network.id)
    assert network.project_id == project.id
    assert network.source_path == "results/net.nc"
    assert network.filename == "net.nc"
    assert network.name == "net"
    assert source.exists()


def test_promotion_of_an_h5_output_works_like_a_netcdf_one(
    promote_env, sample_network
) -> None:
    db, _user, project, _source = promote_env
    sample_network.export_to_hdf5(project_dir(project) / "results" / "net.h5")

    network = promote_network(db, project, "results/net.h5")

    assert Path(network.record_path).is_dir()
    assert network.components_count["Bus"] == 1


def test_promotion_of_an_xlsx_output_works_like_a_netcdf_one(
    promote_env, sample_network
) -> None:
    db, _user, project, _source = promote_env
    sample_network.export_to_excel(project_dir(project) / "results" / "net.xlsx")

    network = promote_network(db, project, "results/net.xlsx")

    assert Path(network.record_path).is_dir()
    assert network.components_count["Bus"] == 1


def test_promotion_rejects_files_of_other_types(promote_env) -> None:
    db, _user, project, _source = promote_env
    put_file(project, "results/notes.txt")

    with pytest.raises(UnsupportedSourceError, match=r"\.h5, \.nc, \.xlsx"):
        promote_network(db, project, "results/notes.txt")


def test_promoting_the_same_output_twice_makes_two_networks(promote_env) -> None:
    db, _user, project, _source = promote_env

    first = promote_network(db, project, "results/net.nc")
    second = promote_network(db, project, "results/net.nc")

    assert second.id != first.id
    assert Path(first.record_path).is_dir()
    assert Path(second.record_path).is_dir()


def test_promotion_leaves_no_temp_source_behind(promote_env) -> None:
    db, _user, project, _source = promote_env

    promote_network(db, project, "results/net.nc")

    # promote_network keys its scratch dir on the project, not a user, since a
    # promotion has no caller to attribute it to.
    project_dir_ = settings.networks_path / str(project.id)
    leftovers = list(project_dir_.glob("_upload_*")) if project_dir_.is_dir() else []
    assert leftovers == []


def test_promotion_with_a_run_links_source_run_id(promote_env) -> None:
    db, _user, project, _source = promote_env
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="https://example.com/wf",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()

    network = promote_network(db, project, "results/net.nc", run=run)

    assert network.source_run_id == run.id


def test_promotion_through_a_cache_symlink_uses_the_key_as_the_display_name(
    store_env, nc_file: Path
) -> None:
    """The cache target's own filename is a scheduler-internal cache key, so
    the suffix check and the reported filename must come from the request
    key rather than from `resolve_workdir_file`'s now fully-resolved return.
    """
    db, _user, project = store_env
    cache_file = snakemake_cache_dir() / "output-cache" / "opaque-cache-key"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(nc_file, cache_file)
    link_cached_output(project, "results/cached.nc", cache_file)

    network = promote_network(db, project, "results/cached.nc")

    assert network.filename == "cached.nc"
    assert network.source_path == "results/cached.nc"


def test_promotion_through_a_pseudo_symlink_imports_the_targets_bytes(
    store_env, nc_file: Path
) -> None:
    db, _user, project = store_env
    cache_file = snakemake_cache_dir() / "output-cache" / "opaque-cache-key"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(nc_file, cache_file)
    pseudo_link(project, "results/cached.nc", str(cache_file))

    network = promote_network(db, project, "results/cached.nc")

    assert network.filename == "cached.nc"
    assert network.source_path == "results/cached.nc"
    assert Path(network.record_path).is_dir()


def test_promotion_inside_a_registered_directory(registered_env, nc_file: Path) -> None:
    db, _user, project = registered_env
    source = Path(project.path) / "results" / "net.nc"
    source.parent.mkdir(parents=True)
    shutil.copy(nc_file, source)

    network = promote_network(db, project, "results/net.nc")

    assert (
        Path(network.record_path).parent
        == Path(project.path) / ".pypsa-app" / "networks"
    )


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


async def test_cascade_delete_removes_the_workdir(promote_env) -> None:
    db, _user, project, _source = promote_env
    promote_network(db, project, "results/net.nc")
    db.commit()
    workdir = project_dir(project)

    await delete_project_cascade(project, db, BackendRegistry())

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
    source = Path(project.path) / "results" / "net.nc"
    source.parent.mkdir(parents=True)
    shutil.copy(nc_file, source)
    promoted = Path(promote_network(db, project, "results/net.nc").record_path)
    db.commit()
    owned = Path(project.path)

    await delete_project_cascade(project, db, BackendRegistry())

    assert owned.is_dir()  # noqa: ASYNC240 single cheap local-FS stat
    assert source.exists()
    assert (owned / ".pypsa-app" / "project.json").exists()
    # A file inside the user's directory is never unlinked, only forgotten.
    assert promoted.exists()  # noqa: ASYNC240 single cheap local-FS stat


def test_deleting_a_promoted_network_removes_its_record(promote_env) -> None:
    db, _user, project, _source = promote_env
    network = promote_network(db, project, "results/net.nc")
    db.commit()
    record_path = Path(network.record_path)

    delete_network_and_record(network, db)

    assert not record_path.exists()


# --- live-run guard -------------------------------------------------------


def _live(db, project, status: RunStatus) -> Run:
    run = Run(id=uuid.uuid4(), project_id=project.id, workflow="wf", status=status)
    db.add(run)
    db.commit()
    return run


def test_live_run_is_none_when_idle_or_terminal(store_env) -> None:
    db, _user, project = store_env
    assert live_run(db, project) is None

    _live(db, project, RunStatus.COMPLETED)

    assert live_run(db, project) is None
    require_workdir_writable(db, project)


def test_live_run_picks_the_oldest_live_run(store_env) -> None:
    db, _user, project = store_env
    older = _live(db, project, RunStatus.RUNNING)
    older.created_at = datetime(2020, 1, 1)  # noqa: DTZ001
    newer = _live(db, project, RunStatus.QUEUED)
    newer.created_at = datetime(2021, 1, 1)  # noqa: DTZ001
    db.commit()

    assert live_run(db, project).id == older.id


def test_write_is_refused_while_live_and_the_detail_names_no_path(
    store_env,
) -> None:
    db, _user, project = store_env
    run = _live(db, project, RunStatus.QUEUED)

    with pytest.raises(RunInProgressError) as exc:
        write_workdir_file(db, project, "a.txt", [b"x"], max_bytes=10)

    assert exc.value.status_code == 409
    assert exc.value.body()["run_id"] == str(run.id)
    assert exc.value.detail == (
        f"run {run.id} (wf) is QUEUED on this project; workdir edits are "
        "refused until it finishes or is cancelled"
    )
    assert not (project_dir(project) / "a.txt").exists()


def test_live_run_detail_hides_an_absolute_workflow_path(store_env) -> None:
    db, _user, project = store_env
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="/home/me/study",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()

    with pytest.raises(RunInProgressError) as exc:
        write_workdir_file(db, project, "a.txt", [b"x"], max_bytes=10)

    assert "/home/me" not in exc.value.detail
    assert f"run {run.id} (workflow) is RUNNING" in exc.value.detail


def test_promotion_is_refused_while_live(promote_env) -> None:
    db, _user, project, _source = promote_env
    _live(db, project, RunStatus.RUNNING)

    with pytest.raises(RunInProgressError):
        promote_network(db, project, "results/net.nc")
