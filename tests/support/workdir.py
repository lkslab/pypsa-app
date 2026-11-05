"""Workdir-store helpers for the workdir tests; the fixtures live in `worlds`."""

from __future__ import annotations

import os
import stat
import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.models import Project, Run, RunStatus
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.git import mark_checkout
from tests.support.jobs import drain_jobs
from tests.support.waiting import wait_for
from tests.support.xattr import plant_guest_stat

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi.testclient import TestClient

API = "/api/v1"
JSON = {"Accept": "application/json"}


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


def add_live_run(db, project, status: RunStatus) -> Run:
    run = Run(id=uuid.uuid4(), project_id=project.id, workflow="wf", status=status)
    db.add(run)
    db.commit()
    return run


def wait_ready(client: TestClient, project_id: str) -> dict:
    """Drain clone jobs until the project's workflow reports ready, return its body."""

    def _ready() -> dict | None:
        drain_jobs()
        res = client.get(f"/projects/{project_id}/workflow")
        assert res.status_code == 200, res.text
        body = res.json()
        return body if body["status"] == "ready" and body["workflow_sha"] else None

    return wait_for(
        _ready, timeout=30, interval=0.05, message="workflow never became ready"
    )


def poll_run_status(client: TestClient, run_id: str, target: str) -> str:
    """Drain run jobs until the run reports ``target``, return the status."""

    def _reached() -> str | None:
        drain_jobs(kinds=("run",))
        res = client.get(f"{API}/runs/{run_id}", headers=JSON)
        assert res.status_code == 200, res.text
        return target if res.json()["status"] == target else None

    return wait_for(
        _reached, timeout=30, interval=0.05, message=f"run {run_id} never {target}"
    )
