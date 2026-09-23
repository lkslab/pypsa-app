"""Report schemas: metadata in the row, the markdown body in a workdir file.

The row (id, name, project_id, timestamps) is the concurrency-tracked handle.
The body lives at ``projects.workdir.report_file_path`` and is read into
``markdown`` only where a caller actually needs the text, never on a list.
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.models import ProjectRole


class ReportListItem(BaseModel):
    id: UUID
    name: str
    project_id: UUID
    # The caller's role on the report's project, stamped by the route that
    # resolved it.
    effective_role: ProjectRole
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ReportResponse(ReportListItem):
    markdown: str


class ReportCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    # Required. A report is an artifact of a project, never loose.
    project_id: UUID
    markdown: str = Field(default="", max_length=200_000)


class ReportUpdate(BaseModel):
    """A save, carrying the updated_at it was based on as a concurrency token.

    A report's project is fixed at creation, so there is no ``project_id``
    field here.
    """

    updated_at: datetime
    name: str | None = None
    markdown: str | None = Field(default=None, max_length=200_000)
