"""Send a Results board entry to the Project report (lkslab/pypsa-app#495).

Lives in the reports domain: the board itself is a charts-domain thing and
may not reach up to reports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.kernel.workdir import read_report_file
from pypsa_app.backend.models import utcnow
from pypsa_app.backend.schemas.boards import BoardSentResponse
from pypsa_app.backend.services.charts.board import entry_definition
from pypsa_app.backend.services.charts.directive import chart_directive
from pypsa_app.backend.services.reports.project_report import ensure_project_report
from pypsa_app.backend.services.reports.report import append_report

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import BoardChart, Project

__all__ = ["send_to_report"]


def send_to_report(
    db: Session, project: Project, entry: BoardChart
) -> BoardSentResponse:
    """Append the entry's chart to the Project report, once.

    The block is the title as a heading, the gist, then the chart directive
    with an empty title: the heading is the title, so the chart's own frame
    draws none under it. A directive already in the report is not appended
    again; the entry is stamped as sent either way.
    """
    definition = entry_definition(entry)
    directive = chart_directive(definition, frame={"title": ""})
    report, _ = ensure_project_report(db, project)
    body = read_report_file(project, report.id)
    if directive not in body:
        report = append_report(
            db, report, f"### {entry.title}\n\n{entry.gist}\n\n{directive}"
        )
    entry.sent_to_report_at = utcnow()
    db.commit()
    db.refresh(entry)
    assert entry.sent_to_report_at is not None  # noqa: S101 - just stamped
    return BoardSentResponse(
        report_id=report.id, sent_to_report_at=entry.sent_to_report_at
    )
