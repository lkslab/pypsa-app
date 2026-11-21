"""Report schemas: metadata and the markdown body in the row.

``ReportRun``/``ReportCellEntry``/``ReportOutputs`` are the run's wire shape.
"""

from datetime import datetime
from typing import Any, Literal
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


class ReportRun(BaseModel):
    """One run's own progress/outcome, the outputs response's ``run`` key."""

    state: Literal["running", "done", "error", "stopped", "timeout", "superseded"]
    started: datetime
    finished: datetime | None
    # A document-prefix run's cell count, and how many of them have reported
    # in so far.
    total: int
    index: int
    reason: str | None
    # The cell the driver last reported starting, None during VM boot and setup.
    current: int | None = None
    # A cancel was requested and the worker has not settled the run yet.
    cancelling: bool


class ReportCellEntry(BaseModel):
    """One cell's last-known outputs, keyed by its code hash so a client can
    tell a fresh output from a stale one carried over from an earlier run."""

    hash: str
    outputs: list[dict[str, Any]]
    stale: bool = False


class ReportOutputs(BaseModel):
    """The run's full shape. ``run`` is ``None`` when no run has ever
    started; ``cells`` is empty the same way."""

    run: ReportRun | None
    cells: list[ReportCellEntry]


class ReportRunStart(BaseModel):
    """A run request body. ``upto`` is a 0-based document cell index; absent
    runs every cell."""

    upto: int | None = None
