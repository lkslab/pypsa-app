"""Helpers shared by the run route tests."""

import uuid

from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
    User,
)
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.git import mark_checkout


def backend(db: Session) -> ComputeBackendRow:
    """One shared backend row: RunSummary serializes it as required."""
    existing = db.scalar(select(ComputeBackendRow))
    if existing:
        return existing
    b = ComputeBackendRow(name="local", type=BackendType.SLURM_SSH)
    db.add(b)
    db.commit()
    return b


def add_run(
    db: Session,
    project: Project,
    *,
    workflow: str = "pypsa-eur",
    status: RunStatus = RunStatus.COMPLETED,
) -> Run:
    run = Run(
        id=uuid.uuid4(),
        backend_id=backend(db).id,
        project_id=project.id,
        workflow=workflow,
        status=status,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def _add_hpc_backend(db: Session) -> ComputeBackendRow:
    b = ComputeBackendRow(
        name=f"hpc-{uuid.uuid4().hex[:6]}",
        type=BackendType.SLURM_SSH,
        is_active=True,
    )
    db.add(b)
    db.commit()
    return b


def add_pinned_project(db: Session, owner: User, workflow_url: str) -> Project:
    """A provisioned project pinned to ``workflow_url``, with a marker clone on disk.

    Only ``has_workflow``'s presence check needs satisfying here, not a
    real git repository — the flow's own git operations on this empty ``.git``
    are exactly what makes the FAILED-fast creation tests fail fast.
    """
    project = Project(name="p", workflow_url=workflow_url, workflow_sha="a" * 40)
    db.add(project)
    db.commit()
    mark_checkout(project_dir(project))
    return project


def add_local_backend(app: FastAPI, db: Session) -> ComputeBackendRow:
    b = ComputeBackendRow(name="local", type=BackendType.LOCAL, is_active=True)
    db.add(b)
    db.commit()
    return b
