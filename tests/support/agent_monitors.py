"""Row builders shared by the monitor test files."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    MonitorKind,
    Run,
    RunJob,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
    StudyRun,
    utcnow,
)
from pypsa_app.backend.services.agent.monitors import arm_monitor

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User


def add_session(db: Session, user: User, project: Project) -> AgentSession:
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return session


def add_run(
    db: Session,
    *,
    project: Project,
    run_id: uuid.UUID | None = None,
    status: RunStatus = RunStatus.COMPLETED,
    exit_code: int | None = 0,
    study_id: uuid.UUID | None = None,
    configfile: str | None = None,
    workflow: str = "pypsa-eur",
) -> Run:
    run = Run(
        id=run_id or uuid.uuid4(),
        project_id=project.id,
        workflow=workflow,
        status=status,
        exit_code=exit_code,
        study_id=study_id,
        configfile=configfile,
    )
    db.add(run)
    db.commit()
    return run


def add_study_run(
    db: Session,
    session: AgentSession,
    run: Run,
    *,
    verdict: str | None = None,
    cause: RunJobCauseClass | None = None,
    verify: list[dict[str, str]] | None = None,
    settled_at: datetime | None = None,
) -> StudyRun:
    """The `StudyRun` row of `run`, settled when `verdict` is given."""
    row = StudyRun(
        run_id=run.id,
        study_id=run.study_id,
        bundle={},
        verify=verify or [],
        submitted_at=utcnow(),
        verdict=verdict,
        cause=cause,
        settled_at=settled_at or (utcnow() if verdict is not None else None),
    )
    db.add(row)
    db.commit()
    return row


def arm_run(db: Session, session: AgentSession, run: Run) -> AgentMonitor:
    """Arm a run monitor on ``session`` over ``run``."""
    return arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )


def fail_job(db: Session, run: Run, job_id: int = 2) -> None:
    """Record a FAILED job of ``run``, the early wake's trigger."""
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=job_id,
            rule="write_output",
            status=RunJobStatus.FAILED,
            error_message="Error in rule write_output:",
        )
    )
    db.commit()
