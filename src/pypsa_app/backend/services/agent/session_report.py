"""A session's own report: a link to one document, created lazily on first write.

The session's Findings document is a `Report` row (`AgentSession.report_id`),
the same document a saved report is, written through `document`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import AgentSession, Report
from pypsa_app.backend.services.reports import document

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.report import ReportResponse
    from pypsa_app.backend.services.access.policy import Access


REPORT_NAME = "Findings"


def session_report(db: Session, session: AgentSession) -> Report | None:
    """The session's own report row, or None before its first write."""
    if session.report_id is None:
        return None
    return db.get(Report, session.report_id)


def _ensure(db: Session, access: Access, session: AgentSession) -> tuple[Report, bool]:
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
    report = document.add_report(db, access, REPORT_NAME, "")
    locked.report_id = report.id
    db.flush()
    return report, True


def edit_session_report(
    db: Session, access: Access, session: AgentSession, old: str, new: str
) -> ReportResponse:
    """Snippet-edit the session's report, a session with none reads as "".

    So only an empty ``old`` can apply, and any refused edit leaves no row.
    """
    document.check_length("old_string", old)
    document.check_length("new_string", new)
    if session.report_id is None and old != "":
        msg = "old_string not found in the report"
        raise UnprocessableError(msg)
    report, _ = _ensure(db, access, session)
    return document.edit_report(db, access, report, old, new)


def save_session_report(
    db: Session,
    access: Access,
    session: AgentSession,
    *,
    expected: datetime | None,
    markdown: str,
) -> ReportResponse:
    """Whole-document save of the session's report.

    The save that creates the row needs no token, every later one does.
    """
    document.check_length("markdown", markdown)
    report, created = _ensure(db, access, session)
    return document.save_report(
        db,
        access,
        report,
        expected=report.updated_at if created else expected,
        name=None,
        markdown=markdown,
    )
