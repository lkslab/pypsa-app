"""Shared workdir-store fixtures and helpers for the workdir and promotion tests."""

import os
import shutil
import stat
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa

from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import Project, Run, RunStatus, User
from tests.helpers.git import mark_checkout
from tests.helpers.xattr import plant_guest_stat


@pytest.fixture
def store_env(app_factory):
    """An app, its admin user, and a project whose workspace is materialized."""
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


@pytest.fixture
def promote_env(store_env, nc_file: Path):
    """A store with a run output .nc placed inside the workdir."""
    db, user, project = store_env
    source = project_dir(project) / "results" / "net.nc"
    source.parent.mkdir(parents=True)
    shutil.copy(nc_file, source)
    return db, user, project, source


def add_live_run(db, project, status: RunStatus) -> Run:
    run = Run(id=uuid.uuid4(), project_id=project.id, workflow="wf", status=status)
    db.add(run)
    db.commit()
    return run
