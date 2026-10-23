"""A project's Project report and, next, its networks' Results boards
(lkslab/pypsa-app#495).

Mounted under ``/projects``. Like the network routes, a record path travels
as a query parameter, since paths hold slashes.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import Authorized, get_db, require_project
from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.report import ReportResponse
from pypsa_app.backend.services.reports.project_report import (
    project_report_response,
)

router = APIRouter()


@router.get("/{project_id}/report")
def get_project_report(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
) -> ReportResponse:
    """The project's Project report, made on the first call."""
    return project_report_response(db, auth.model, auth.access)
