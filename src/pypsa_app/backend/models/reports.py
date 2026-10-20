"""Reports and their cell runs."""

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    TIMESTAMP,
    ForeignKey,
    Index,
    String,
)
from sqlalchemy.orm import (
    Mapped,
    column_property,
    mapped_column,
    relationship,
)
from sqlalchemy.sql import exists, func, text, true

from pypsa_app.backend.models.base import Base, str_enum, utcnow
from pypsa_app.backend.models.infra import Job

if TYPE_CHECKING:
    from pypsa_app.backend.models.projects import Project


class Report(Base):
    """A document's metadata. The markdown body lives in a workdir file.

    Its own table rather than a blob on the network: a report is a project-level
    artifact, and ``updated_at`` doubles as the save endpoint's concurrency token.
    """

    __tablename__ = "reports"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    project: Mapped["Project"] = relationship(foreign_keys=[project_id])

    name: Mapped[str] = mapped_column(String(255))

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
        nullable=False,
    )


class ReportRunStatus(enum.StrEnum):
    """A report cell run's lifecycle, stored as a native enum."""

    RUNNING = "running"
    DONE = "done"
    ERROR = "error"
    TIMEOUT = "timeout"
    STOPPED = "stopped"
    SUPERSEDED = "superseded"


class ReportCellRun(Base):
    """One run of a report's python cells, run by the worker's `cell_run` job."""

    __tablename__ = "report_runs"
    __table_args__ = (
        # At most one running row per report, so two starts can never both win.
        Index(
            "uq_report_runs_one_running",
            "report_id",
            unique=True,
            sqlite_where=text("status = 'running'"),
            postgresql_where=text("status = 'running'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    report_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("reports.id", ondelete="CASCADE"), index=True, nullable=False
    )
    status: Mapped[ReportRunStatus] = mapped_column(
        str_enum(ReportRunStatus, "report_run_status"), nullable=False
    )
    reason: Mapped[str | None] = mapped_column(String(500))
    total: Mapped[int] = mapped_column(nullable=False)
    cell_index: Mapped[int] = mapped_column(default=0, nullable=False)
    # The cell the driver last reported starting, None during boot and setup.
    current: Mapped[int | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    # The run's `CellSpec` list (the cells up to `total`), so the worker rebuilds
    # its request from the row alone.
    cells: Mapped[Any | None] = mapped_column(JSON)
    # A cancel was requested on the run's open job and the worker has not settled it.
    cancelling: Mapped[bool] = column_property(
        exists().where(
            Job.kind == "cell_run",
            Job.ref_id == id,  # noqa: A003
            Job.done_at.is_(None),
            Job.cancel_requested.is_(true()),
        ),
    )
