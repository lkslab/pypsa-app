"""The Project report: the one document per project the user curates.

One `Report` row per project carries `project_report=True`, guarded by a
partial unique index. It is created lazily, on the first read, send or agent
write, so a project without one costs nothing; a deleted one is made afresh.
Old per-session "Findings" rows stay what they are, plain reports
(lkslab/pypsa-app#495).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.kernel.workdir import write_report_file
from pypsa_app.backend.models import Report
from pypsa_app.backend.services.reports.report import report_response

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.policy import Access
    from pypsa_app.backend.schemas.report import ReportResponse

__all__ = [
    "PROJECT_REPORT_NAME",
    "ensure_project_report",
    "project_report",
    "project_report_response",
]

PROJECT_REPORT_NAME = "Project report"


def project_report(db: Session, project: Project) -> Report | None:
    """The project's Project report row, or None before its first use."""
    return db.scalar(
        select(Report).where(Report.project_id == project.id, Report.project_report)
    )


def ensure_project_report(db: Session, project: Project) -> tuple[Report, bool]:
    """The project's Project report row and whether this call created it.

    Creation commits, so the row is there for whoever reads next. Two parallel
    first uses are settled by the partial unique index: the loser re-reads the
    winner's row.
    """
    existing = project_report(db, project)
    if existing is not None:
        return existing, False
    report = Report(
        project_id=project.id, name=PROJECT_REPORT_NAME, project_report=True
    )
    db.add(report)
    try:
        db.flush()
        write_report_file(project, report.id, "")
        db.commit()
    except IntegrityError:
        db.rollback()
        won = project_report(db, project)
        if won is None:  # pragma: no cover - the index refused for another reason
            raise
        return won, False
    db.refresh(report)
    return report, True


def project_report_response(
    db: Session, project: Project, access: Access
) -> ReportResponse:
    """The Project report as the reports API hands a report out, made on demand."""
    report, _ = ensure_project_report(db, project)
    return report_response(report, access)
