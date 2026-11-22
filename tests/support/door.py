"""Helpers that put a project's files behind the door in a given state."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.models import FileFill, Project, Run, RunStatus
from pypsa_app.backend.services.projects import files, fill
from pypsa_app.backend.workdir.manifest import read_manifest
from pypsa_app.backend.workdir.paths import project_dir

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from tests.support.fakes.compute import FakeComputeBackend


async def index_remote(
    db: Session, project: Project, fake: FakeComputeBackend, files_: dict[str, bytes]
) -> None:
    fake.remote_files.update(files_)
    await files.refresh(db, project, "slurm")


def add_live_run(db: Session, project: Project) -> Run:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()
    return run


def open_fill_row(db: Session, project: Project, paths: list[str]) -> FileFill:
    """An open fill over `paths` of the `slurm` source, half done."""
    entries = [
        e for e in read_manifest(project_dir(project)).entries if e.path in paths
    ]
    row = fill.start_fill(db, project, "slurm", entries)
    row.status = "running"
    row.bytes_done = 1
    db.commit()
    return row
