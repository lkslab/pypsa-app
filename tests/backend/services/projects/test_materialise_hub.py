"""`ensure_current` rebuilds a cold or stale workdir from the project's snapshot."""

from __future__ import annotations

import os
import shutil
import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, Run, RunStatus
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.workdir.manifest import link_hash
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.git import git
from tests.support.hubstore import moto_bucket
from tests.support.settings import settings_override
from tests.support.workdir import put_file

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session


@pytest.fixture
def world(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project]]:
    db, _user, project = store_env
    for _ in moto_bucket(monkeypatch):
        yield db, project


def _publish(db: Session, project: Project) -> int:
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    result = hub.publish_project(project.id)
    assert result.version is not None
    return result.version


def _init_repo(project: Project) -> None:
    root = project_dir(project)
    shutil.rmtree(root / ".git", ignore_errors=True)
    git("init", "-q", "-b", "main", cwd=root)
    put_file(project, "config.yaml", b"a: 1\n")
    git("add", "config.yaml", cwd=root)
    git("commit", "-qm", "init", cwd=root)
    git("update-ref", "refs/pypsa-app/anchor-1", "HEAD", cwd=root)


def test_a_deleted_workdir_is_rebuilt_with_link_mtimes_and_git_refs(world) -> None:
    db, project = world
    _init_repo(project)
    root = project_dir(project)
    big = put_file(project, "results/net.nc", b"netcdf" * 100)
    big.touch()
    os.utime(big, ns=(1_600_000_000 * 10**9,) * 2)
    head = git("rev-parse", "HEAD", cwd=root)
    _publish(db, project)
    shutil.rmtree(root)

    done = hub.ensure_current(project.id)

    assert done is not None
    assert (root / "results/net.nc").read_bytes() == b"netcdf" * 100
    assert (root / "results/net.nc").is_symlink()
    assert (root / "results/net.nc").lstat().st_mtime_ns == 1_600_000_000 * 10**9
    assert link_hash(root / "results/net.nc") is not None
    assert git("rev-parse", "HEAD", cwd=root) == head
    assert git("rev-parse", "refs/pypsa-app/anchor-1", cwd=root) == head


def test_a_warm_workdir_at_the_current_version_is_untouched(world) -> None:
    db, project = world
    put_file(project, "a.txt", b"a")
    _publish(db, project)
    put_file(project, "a.txt", b"edited locally")

    assert hub.ensure_current(project.id) is None

    assert (project_dir(project) / "a.txt").read_bytes() == b"edited locally"


def test_a_stale_version_is_brought_forward_and_deleted_files_go(world) -> None:
    db, project = world
    root = project_dir(project)
    put_file(project, "keep.txt", b"keep")
    put_file(project, "gone.txt", b"gone")
    _publish(db, project)
    (root / "gone.txt").unlink()
    v2 = _publish(db, project)
    put_file(project, "gone.txt", b"gone")
    hub._write_marker(root, v2 - 1)

    done = hub.ensure_current(project.id)

    assert done is not None
    assert (root / "keep.txt").read_bytes() == b"keep"
    assert not (root / "gone.txt").exists()
    assert hub._marker_version(root) == v2


def test_a_workdir_with_unpublished_changes_is_left_alone(world) -> None:
    db, project = world
    put_file(project, "a.txt", b"a")
    _publish(db, project)
    hub._write_marker(project_dir(project), 0)
    put_file(project, "a.txt", b"newer")
    hub.request_publish(db, project.id, cause="write")
    db.commit()

    assert hub.ensure_current(project.id) is None

    assert (project_dir(project) / "a.txt").read_bytes() == b"newer"


def test_no_snapshot_means_nothing_to_do(world) -> None:
    _db, project = world
    with new_session() as other:
        assert other.get(Project, project.id).snapshot_version is None
    assert hub.ensure_current(project.id) is None


def test_the_boot_sweep_rebuilds_cold_workdirs_and_logs_failures(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project = world
    put_file(project, "a.txt", b"a")
    _publish(db, project)
    shutil.rmtree(project_dir(project))

    assert hub.materialise_all() == 1
    assert (project_dir(project) / "a.txt").read_bytes() == b"a"

    shutil.rmtree(project_dir(project))
    monkeypatch.setattr(hub, "ensure_current", lambda _id: 1 / 0)
    assert hub.materialise_all() == 0


def test_a_marker_newer_than_the_snapshot_is_not_rebuilt_over(world) -> None:
    db, project = world
    root = project_dir(project)
    put_file(project, "a.txt", b"a")
    v1 = _publish(db, project)
    put_file(project, "a.txt", b"newer")
    hub._write_marker(root, v1 + 1)

    assert hub._materialise_locked(project.id, hub.bucket(), root, None, None) is None

    assert (root / "a.txt").read_bytes() == b"newer"


def test_a_live_run_keeps_the_workdir_but_its_own_entry_may_rebuild(world) -> None:
    db, project = world
    root = project_dir(project)
    put_file(project, "a.txt", b"a")
    v1 = _publish(db, project)
    put_file(project, "a.txt", b"mid-run")
    hub._write_marker(root, v1 - 1)
    run = Run(
        id=uuid.uuid4(), project_id=project.id, workflow="w", status=RunStatus.RUNNING
    )
    db.add(run)
    db.commit()

    assert hub.ensure_current(project.id) is None
    assert (root / "a.txt").read_bytes() == b"mid-run"

    assert hub.ensure_current(project.id, own_run=run.id) is not None
    assert (root / "a.txt").read_bytes() == b"a"


def test_a_registered_project_is_never_rebuilt(world) -> None:
    db, project = world
    put_file(project, "a.txt", b"a")
    _publish(db, project)
    shutil.rmtree(project_dir(project))
    project.path = "/somewhere"
    db.commit()

    assert hub.ensure_current(project.id) is None


def _lazy_world(world, monkeypatch: pytest.MonkeyPatch):
    db, project = world
    settings_override(mode="server", store_lazy_min_bytes=100)
    root = project_dir(project)
    put_file(project, "big.nc", b"b" * 500)
    put_file(project, "small.nc", b"s" * 10)
    v = _publish(db, project)
    shutil.rmtree(root)
    return project, root, v


def test_a_large_row_is_a_dangling_link_and_a_small_one_a_file(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, root, _v = _lazy_world(world, monkeypatch)

    assert hub.ensure_current(project.id) is not None

    assert (root / "big.nc").is_symlink()
    assert not (root / "big.nc").exists()
    assert (root / "small.nc").read_bytes() == b"s" * 10


def test_a_git_tracked_row_is_a_file_however_large(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project = world
    settings_override(mode="server", store_lazy_min_bytes=100)
    _init_repo(project)
    root = project_dir(project)
    put_file(project, "config.yaml", b"a: 1\n" * 100)
    git("add", "config.yaml", cwd=root)
    git("commit", "-qm", "big", cwd=root)
    _publish(db, project)
    shutil.rmtree(root)

    hub.ensure_current(project.id)

    assert (root / "config.yaml").read_bytes() == b"a: 1\n" * 100


def test_fetch_into_tier_fetches_once_and_returns_the_object(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, root, _v = _lazy_world(world, monkeypatch)
    hub.ensure_current(project.id)
    digest = link_hash(root / "big.nc")

    path = hub.fetch_into_tier(digest, 500)

    assert path.read_bytes() == b"b" * 500
    assert (root / "big.nc").read_bytes() == b"b" * 500


def test_eager_fills_dangling_links_at_the_current_version(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, root, _v = _lazy_world(world, monkeypatch)
    hub.ensure_current(project.id)
    assert not (root / "big.nc").exists()

    assert hub.ensure_current(project.id) is None
    assert not (root / "big.nc").exists()
    assert hub.ensure_current(project.id, eager=True) is not None

    assert (root / "big.nc").read_bytes() == b"b" * 500
    assert hub.ensure_current(project.id, eager=True) is None
