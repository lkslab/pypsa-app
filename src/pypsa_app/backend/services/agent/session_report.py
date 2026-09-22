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
from pypsa_app.backend.services.report import create_report

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession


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

    Imports `SubagentSessionError` at call time, not at module load: `session`
    (its home) imports `monitors`, which imports `bundle`, which imports this
    module's sibling `artifacts` for its own `read_artifact` -- a module-level
    import here would be circular.
    """
    from pypsa_app.backend.services.agent.session import (  # noqa: PLC0415
        SubagentSessionError,
    )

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
