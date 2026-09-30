"""A session's own report, its Findings: one row, created lazily on first write.

The session's `Report` row (`AgentSession.report_id`) is the plots-only
summary the active agent curates through `services.agent.findings`; it is
named "Findings" and is an ordinary project report the user edits like any
other.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.models import Report
from pypsa_app.backend.services.agent.errors import ReportNotInProjectError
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


FINDINGS_NAME = "Findings"


def session_report(db: Session, session: AgentSession) -> Report | None:
    """The session's own report row, or None before its first write."""
    if session.report_id is None:
        return None
    return db.get(Report, session.report_id)


def ensure_session_report(db: Session, session: AgentSession) -> Report:
    """The session's report row, creating it on first call, named "Findings"."""
    existing = session_report(db, session)
    if existing is not None:
        return existing
    report = create_report(db, session.project, FINDINGS_NAME, "")
    session.report_id = report.id
    db.commit()
    db.refresh(session)
    return report
