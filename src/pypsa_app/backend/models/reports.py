"""Reports."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    TIMESTAMP,
    ForeignKey,
    Index,
    String,
    Text,
)
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
    relationship,
)
from sqlalchemy.sql import func

from pypsa_app.backend.models.base import Base, utcnow

if TYPE_CHECKING:
    from pypsa_app.backend.models.projects import Project


class Report(Base):
    """A document: its metadata and its markdown body.

    ``updated_at`` doubles as the save endpoint's concurrency token.
    """

    __tablename__ = "reports"
    __table_args__ = (
        Index("uq_reports_project_slug", "project_id", "slug", unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    project: Mapped["Project"] = relationship(foreign_keys=[project_id])

    name: Mapped[str] = mapped_column(String(255))
    # The agent-facing handle: unique per project, fixed at creation.
    slug: Mapped[str] = mapped_column(String(255), nullable=False)
    markdown: Mapped[str] = mapped_column(Text, default="", nullable=False)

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
