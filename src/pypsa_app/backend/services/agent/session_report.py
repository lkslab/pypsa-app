"""A session's own report: one row, created lazily on first write.

The session's Findings document is its `Report` row
(`AgentSession.report_id`), the same document a saved report is.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import AgentSession, ProjectRole, Report
from pypsa_app.backend.policy import require
from pypsa_app.backend.services.agent.errors import (
    ReportConflictError,
)
from pypsa_app.backend.services.agent.results import AgentReportResponse
from pypsa_app.backend.services.reports.report import (
    edit_report,
    save_report,
)
from pypsa_app.backend.workdir.workdir import (
    read_report_file,
    write_report_file,
)

if TYPE_CHECKING:
    from datetime import datetime
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.policy import Access


REPORT_NAME = "Findings"


def _current_body(report: Report) -> dict[str, Any]:
    """The report as the tools hand it out, for a 409's ``current``."""
    return AgentReportResponse(
        report_id=report.id,
        name=report.name,
        markdown=read_report_file(report.project, report.id),
        updated_at=report.updated_at,
    ).model_dump(mode="json")


def bound_report_id(db: Session, project: Project, report_id: UUID) -> UUID:
    """Validate a session-creation ``report_id`` belongs to ``project``.

    An unknown id and one from another project both raise
    ``NotFoundError``, so a report id never leaks across projects.
    """
    report = db.get(Report, report_id)
    if report is None or report.project_id != project.id:
        msg = "Report not found"
        raise NotFoundError(msg)
    return report.id


def session_report(db: Session, session: AgentSession) -> Report | None:
    """The session's own report row, or None before its first write."""
    if session.report_id is None:
        return None
    return db.get(Report, session.report_id)


def _ensure(db: Session, session: AgentSession) -> tuple[Report, bool]:
    """The session's report row and whether this call created it.

    Locks the AgentSession row first, then re-checks ``report_id``, so two
    parallel first writes serialise here and only one creates the row. The
    row is flushed, never committed: it commits with the write that follows,
    and a refused write rolls it back.
    """
    locked = db.execute(
        select(AgentSession)
        .where(AgentSession.id == session.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    existing = session_report(db, locked)
    if existing is not None:
        return existing, False
    report = Report(project_id=locked.project_id, name=REPORT_NAME)
    db.add(report)
    db.flush()
    write_report_file(locked.project, report.id, "")
    locked.report_id = report.id
    db.flush()
    return report, True


def edit_session_report(
    db: Session, access: Access, session: AgentSession, old: str, new: str
) -> Report:
    """Snippet-edit the session's report, a session with none reads as "".

    So only an empty ``old`` can apply, and any refused edit leaves no row.
    """
    require(access, ProjectRole.EDITOR)
    if session.report_id is None and old != "":
        msg = "old_string not found in the report"
        raise UnprocessableError(msg)
    report, _ = _ensure(db, session)
    return edit_report(db, report, old, new)


def save_session_report(
    db: Session,
    access: Access,
    session: AgentSession,
    *,
    expected: datetime | None,
    markdown: str,
) -> Report:
    """Whole-document save of the session's report.

    The save that creates the row needs no token, every later one does.
    """
    require(access, ProjectRole.EDITOR)
    report, created = _ensure(db, session)
    return save_report(
        db,
        report,
        expected=report.updated_at if created else expected,
        name=None,
        markdown=markdown,
        conflict=lambda current: ReportConflictError(_current_body(current)),
    )
