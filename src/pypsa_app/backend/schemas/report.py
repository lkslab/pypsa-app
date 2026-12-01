"""Report schemas: metadata and the markdown body in the row."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from pypsa_app.backend.models import ProjectRole

REPORT_TEXT_MAX = 200_000


class ReportListItem(BaseModel):
    id: UUID
    name: str
    slug: str
    project_id: UUID
    # The caller's role on the report's project, stamped by the route that
    # resolved it.
    effective_role: ProjectRole
    created_at: datetime
    updated_at: datetime


class ReportResponse(ReportListItem):
    markdown: str


class ReportCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    # Required. A report is an artifact of a project, never loose.
    project_id: UUID
    markdown: str = Field(default="", max_length=REPORT_TEXT_MAX)


class ReportUpdate(BaseModel):
    """A save, carrying the updated_at it was based on as a concurrency token.

    A report's project is fixed at creation, so there is no ``project_id``
    field here.
    """

    updated_at: datetime
    name: str | None = None
    markdown: str | None = Field(default=None, max_length=REPORT_TEXT_MAX)


class ReportAppend(BaseModel):
    """Text to append to the end of the report body."""

    markdown: str = Field(min_length=1, max_length=REPORT_TEXT_MAX)

    @field_validator("markdown")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            msg = "markdown must not be blank"
            raise ValueError(msg)
        return value


class ReportAppendResponse(BaseModel):
    """The report after an append, and whether the block was written."""

    report: ReportResponse
    appended: bool
