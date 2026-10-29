"""A study's row lifecycle: open with the skill load, closed on a result run."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import AgentSession, Study, StudyRun, utcnow


def open_study_of(db: Session, session_id: UUID) -> Study | None:
    """The session's study with no `closed_at`, `None` when there is none."""
    return db.scalars(
        select(Study)
        .where(Study.session_id == session_id, Study.closed_at.is_(None))
        .order_by(Study.created_at.desc())
    ).first()


def latest_study_of(db: Session, session_id: UUID) -> Study | None:
    """The session's newest study by `created_at`, open or closed."""
    return db.scalars(
        select(Study)
        .where(Study.session_id == session_id)
        .order_by(Study.created_at.desc())
    ).first()


def open_study(db: Session, session: AgentSession) -> Study:
    """The session's open study, inserted and flushed when it has none."""
    study = open_study_of(db, session.id)
    if study is None:
        study = Study(project_id=session.project_id, session_id=session.id)
        db.add(study)
        db.flush()
    return study


def prior_run_ids(db: Session, study_id: UUID) -> list[UUID]:
    """The run ids of the study's submissions, oldest first."""
    return list(
        db.scalars(
            select(StudyRun.run_id)
            .where(StudyRun.study_id == study_id)
            .order_by(StudyRun.submitted_at, StudyRun.run_id)
        )
    )


def mark_closed(db: Session, study: Study, run_id: UUID) -> None:
    """Stamp the study closed on `run_id`. Caller checks the run may close it."""
    study.closed_at = utcnow()
    study.result_run_id = run_id
    db.flush()


__all__ = [
    "latest_study_of",
    "mark_closed",
    "open_study",
    "open_study_of",
    "prior_run_ids",
]
