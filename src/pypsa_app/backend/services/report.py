"""Report response assembly.

The row carries metadata and the concurrency token. The markdown body lives in
a workdir file (`project_workdir.report_file_path`), read only where a caller
actually needs the text.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.report import ReportListItem, ReportResponse
from pypsa_app.backend.services.project_workdir import read_report_file

if TYPE_CHECKING:
    from pypsa_app.backend.models import ProjectRole, Report
    from pypsa_app.backend.policy import Access


def _role(access: Access) -> ProjectRole:
    """``access.role`` is only ``None`` before any access check runs, which
    never happens here because every caller already resolved the access
    that reached this report.
    """
    role = access.role
    if role is None:  # pragma: no cover, access is always resolved by this point
        msg = "report response built without a resolved role"
        raise AssertionError(msg)
    return role


def report_list_item(report: Report, access: Access) -> ReportListItem:
    """A report's list entry, stamped with the access it was resolved under.
    No file read: a list never needs the markdown body.
    """
    return ReportListItem(
        id=report.id,
        name=report.name,
        project_id=report.project_id,
        effective_role=_role(access),
        created_at=report.created_at,
        updated_at=report.updated_at,
    )


def report_response(report: Report, access: Access) -> ReportResponse:
    """A report's full response, its markdown read from the workdir file."""
    return ReportResponse(
        id=report.id,
        name=report.name,
        project_id=report.project_id,
        markdown=read_report_file(report.project, report.id),
        effective_role=_role(access),
        created_at=report.created_at,
        updated_at=report.updated_at,
    )
