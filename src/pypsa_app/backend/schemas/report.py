"""Report schemas: metadata in the row, the markdown body in a workdir file.

The row (id, name, project_id, timestamps) is the concurrency-tracked handle.
The body lives at ``projects.workdir.report_file_path`` and is read into
``markdown`` only where a caller actually needs the text, never on a list.

``ReportRun``/``ReportCellEntry``/``ReportOutputs`` are the run sidecar's own
shape (``projects.workdir.report_outputs_path``), owned by
``services.report_runs``.
"""

from datetime import datetime
from typing import Any, Literal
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


class ReportRun(BaseModel):
    """One run's own progress/outcome, the sidecar's ``run`` key."""

    state: Literal["running", "done", "error", "stopped", "timeout", "superseded"]
    started: datetime
    finished: datetime | None
    # A document-prefix run's cell count, and how many of them have reported
    # in so far.
    total: int
    index: int
    reason: str | None
    # The cell the driver last reported starting, None until the first one
    # has, which is the VM boot and interpreter setup.
    current: int | None = None


class ReportCellEntry(BaseModel):
    """One cell's last-known outputs, keyed by its code hash so a client can
    tell a fresh output from a stale one carried over from an earlier run."""

    hash: str
    outputs: list[dict[str, Any]]


class ReportOutputs(BaseModel):
    """The run sidecar's full shape. ``run`` is ``None`` when no run has ever
    started; ``cells`` is empty the same way."""

    run: ReportRun | None
    cells: list[ReportCellEntry]


class ReportRunStart(BaseModel):
    """A run request body. ``upto`` is a 0-based document cell index; absent
    runs every cell."""

    upto: int | None = None
