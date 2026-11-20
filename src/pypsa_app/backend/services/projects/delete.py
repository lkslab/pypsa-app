"""Project deletion: flag live work, release runs, one row delete, then files."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend import jobs
from pypsa_app.backend.models import (
    OPEN_STATUSES,
    AgentMessage,
    AgentSession,
    Project,
    ProjectRole,
    Report,
    ReportCellRun,
    ReportRunStatus,
    Run,
)
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.services.access.policy import Access, require
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.workdir.paths import delete_project_files, project_dir

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable, Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.settings import JobKind


def _flag_live_jobs(db: Session, project: Project) -> None:
    """Ask the project's open clone, turns and running cell runs to stop, no waiting."""
    turns = db.scalars(
        select(AgentMessage.id)
        .join(AgentSession, AgentMessage.session_id == AgentSession.id)
        .where(
            AgentSession.project_id == project.id,
            AgentMessage.status.in_(OPEN_STATUSES),
        )
    ).all()
    cell_runs = db.scalars(
        select(ReportCellRun.id)
        .join(Report, ReportCellRun.report_id == Report.id)
        .where(
            Report.project_id == project.id,
            ReportCellRun.status == ReportRunStatus.RUNNING,
        )
    ).all()
    targets: list[tuple[JobKind, Sequence[uuid.UUID]]] = [
        ("clone", [project.id]),
        ("turn", turns),
        ("cell_run", cell_runs),
    ]
    for kind, ref_ids in targets:
        for ref_id in ref_ids:
            if not jobs.request_cancel(db, kind, ref_id).held:
                jobs.mark_done(db, kind, ref_id)
    db.commit()


def drop_project(db: Session, project: Project) -> None:
    """Delete the project row, which the database cascades to every child, then files.

    Rows go first: work in flight then finds no row and cannot re-create the files
    removed after.
    """
    root = project_dir(project)
    registered = project.path is not None
    db.delete(project)
    db.commit()
    delete_project_files(root, registered=registered)


async def delete_project(
    db: Session, access: Access, *, add_task: Callable[..., object]
) -> MessageResponse:
    """Delete a project and everything attached to it, queueing each run's callback."""
    require(access, ProjectRole.OWNER)
    project = access.project
    registered = project.path is not None
    await run_in_threadpool(_flag_live_jobs, db, project)
    runs = db.scalars(select(Run).where(Run.project_id == project.id)).all()
    for run in runs:
        await control.release_run(db, run, add_task=add_task)
    await run_in_threadpool(drop_project, db, project)
    return MessageResponse(
        message="Project unregistered" if registered else "Project deleted"
    )
