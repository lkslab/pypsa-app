"""The run guard: a project's live run and the workdir-write refusal."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import sqlalchemy as sa

from pypsa_app.backend.errors import ConflictError
from pypsa_app.backend.models import Run, RunStatus

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


def run_label(run: Run) -> str:
    """A client-safe name for a run: its configfile, never an absolute path.

    A registered project stores its directory in ``Run.workflow``, so an
    absolute value falls back to a neutral label.
    """
    if run.configfile:
        return run.configfile
    if run.workflow.startswith("/"):
        return "workflow"
    return run.workflow


class RunInProgressError(ConflictError):
    """A workdir write was refused while a run is live on the project."""

    def __init__(self, run: Run) -> None:
        self.run_id = run.id
        super().__init__(
            f"run {run.id} ({run_label(run)}) is {run.status.value} "
            "on this project; workdir edits are refused until it finishes "
            "or is cancelled"
        )

    def extras(self) -> dict[str, Any]:
        """The blocking run's id."""
        return {"run_id": str(self.run_id)}


def live_run(db: Session, project: Project) -> Run | None:
    """The oldest QUEUED or RUNNING run on the project, if any."""
    return db.scalars(
        sa.select(Run)
        .where(
            Run.project_id == project.id,
            Run.status.in_((RunStatus.QUEUED, RunStatus.RUNNING)),
        )
        .order_by(Run.created_at.asc())
        .limit(1)
    ).first()


def current_run_id(db: Session, project: Project) -> str | None:
    """The id of the oldest live run on the project, as a string, if any."""
    run = live_run(db, project)
    return None if run is None else str(run.id)


def require_workdir_writable(db: Session, project: Project) -> None:
    """Refuse a workdir write while a run is live on the project."""
    run = live_run(db, project)
    if run is not None:
        raise RunInProgressError(run)
