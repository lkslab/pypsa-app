"""A session's own report: one row, created lazily on first write.

report.md used to be a session-dir file; it is now the session's `Report`
row (`AgentSession.report_id`), so the study skill's report artifact and a
saved report are the same document. A subagent's own child session never
gets one of its own -- it is scratch space for the dispatching turn, not a
project deliverable.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.models import Report
from pypsa_app.backend.services.agent.errors import (
    ReportNotInProjectError,
    SubagentSessionError,
)
from pypsa_app.backend.services.report import create_report

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Project


def bound_report_id(db: Session, project: Project, report_id: UUID) -> UUID:
    """Validate a session-creation ``report_id`` belongs to ``project``.

    An unknown id and one from another project both raise
    ``ReportNotInProjectError``, so a report id never leaks across projects.
    """
    report = db.get(Report, report_id)
    if report is None or report.project_id != project.id:
        raise ReportNotInProjectError
    return report.id


def session_report(db: Session, session: AgentSession) -> Report | None:
    """The session's own report row, or None before its first write."""
    if session.report_id is None:
        return None
    return db.get(Report, session.report_id)


def ensure_session_report(
    db: Session, session: AgentSession, *, name: str | None = None
) -> Report:
    """The session's report row, creating it on first call.

    Named ``name`` or, for the study path, the session's own name. Refuses on
    a subagent's own child session: it never creates a report of its own.
    """
    existing = session_report(db, session)
    if existing is not None:
        return existing
    if session.subagent_name is not None:
        msg = "This session belongs to a subagent and cannot create a report."
        raise SubagentSessionError(msg)
    report = create_report(db, session.project, name or session.name, "")
    session.report_id = report.id
    db.commit()
    db.refresh(session)
    return report
