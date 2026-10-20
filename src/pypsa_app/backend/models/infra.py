"""The job queue, upload tasks, worker instances and runtime settings."""

import enum
import uuid
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import (
    JSON,
    TIMESTAMP,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
)
from sqlalchemy.sql import false, func, text

from pypsa_app.backend.models.base import Base, str_enum, utcnow


class Job(Base):
    """One unit of work for the worker, claimed through a lease.

    Status-less, the business row (run, task) keeps the domain status.
    """

    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_claim", "kind", "done_at", "lease_until"),
        # One held row per group, so two claimers can never both win a group.
        Index(
            "uq_jobs_group_held",
            "group_key",
            unique=True,
            sqlite_where=text("claimed_by IS NOT NULL AND done_at IS NULL"),
            postgresql_where=text("claimed_by IS NOT NULL AND done_at IS NULL"),
        ),
        Index(
            "uq_jobs_ref_open",
            "kind",
            "ref_id",
            unique=True,
            sqlite_where=text("done_at IS NULL"),
            postgresql_where=text("done_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    ref_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    group_key: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, server_default=func.now(), nullable=False
    )
    # No foreign key: the reaper deletes instances and their jobs in either order.
    claimed_by: Mapped[uuid.UUID | None] = mapped_column()
    lease_until: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    heartbeat_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    done_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)


TaskKind = Literal["clone", "upload", "upload_url", "convert"]


class TaskStatus(enum.StrEnum):
    """A short task's lifecycle, stored as a native enum."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Task(Base):
    """A short background task (clone, upload, convert) and its outcome."""

    __tablename__ = "tasks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[TaskStatus] = mapped_column(
        str_enum(TaskStatus, "task_status"),
        default=TaskStatus.QUEUED,
        nullable=False,
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    label: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), unique=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)


class Instance(Base):
    """One running api or worker process, alive while its heartbeat is fresh.

    Rows owned by an instance carry its id without a foreign key, so the reaper
    deletes instances and the rows they owned in either order.
    """

    __tablename__ = "instances"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(TIMESTAMP, nullable=False)
    heartbeat_at: Mapped[datetime] = mapped_column(TIMESTAMP, nullable=False)
    hostname: Mapped[str] = mapped_column(String(255))
    pid: Mapped[int] = mapped_column(Integer)
    # Job kinds served, comma-padded (",run,task,") so LIKE ',<kind>,' is exact.
    kinds: Mapped[str] = mapped_column(
        String(64), default=",", server_default=",", nullable=False
    )


class RuntimeSetting(Base):
    """Generic key-value store for settings a local user edits from the UI.

    Server mode keeps these env-only, so the table only fills in local mode.
    """

    __tablename__ = "runtime_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
        nullable=False,
    )
