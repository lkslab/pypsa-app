"""Helpers shared by the run route tests."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from fastapi import FastAPI
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from pypsa_app.backend.database import get_engine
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


@dataclass
class Statements:
    """The SQL the engine ran inside a `captured_statements` block."""

    executed: list[tuple[str, bool]] = field(default_factory=list)

    def touching(self, table: str) -> list[tuple[str, bool]]:
        return [(sql, many) for sql, many in self.executed if table in sql]


@contextmanager
def captured_statements() -> Iterator[Statements]:
    """Record every `(statement, executemany)` the engine runs in the block."""
    captured = Statements()

    def _capture(conn, cursor, statement, parameters, context, executemany) -> None:
        captured.executed.append((statement, executemany))

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        yield captured
    finally:
        event.remove(engine, "before_cursor_execute", _capture)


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
