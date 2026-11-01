"""Projects and their members."""

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    TIMESTAMP,
    Boolean,
    ForeignKey,
    String,
    Text,
)
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
    relationship,
)
from sqlalchemy.sql import false, func

from pypsa_app.backend.models.base import Base, str_enum, utcnow

if TYPE_CHECKING:
    from pypsa_app.backend.models.accounts import User


class ProjectRole(enum.StrEnum):
    """A user's project-scoped role, gating what they may do within it.

    Ranked viewer < editor < owner, always resolved per user and project
    rather than read off a row directly.
    """

    OWNER = "owner"
    EDITOR = "editor"
    VIEWER = "viewer"


class Project(Base):
    """A container grouping networks, runs, sessions and reports under one owner."""

    __tablename__ = "projects"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)

    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)

    # Null means provisioned under projects_path/{id}. Unique per directory.
    path: Mapped[str | None] = mapped_column(Text, unique=True)

    # Read from origin/HEAD at checkout or registration.
    workflow_url: Mapped[str | None] = mapped_column(Text)

    # The ref the clone was asked for, null for the remote's default branch.
    workflow_ref: Mapped[str | None] = mapped_column(Text)

    workflow_error: Mapped[str | None] = mapped_column(Text)

    # Immutable commit the diff story measures against, read from origin/HEAD.
    workflow_sha: Mapped[str | None] = mapped_column(String(40))

    # When true, active users without a membership row get implicit VIEWER access.
    instance_visible: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False, index=True
    )
    # True until a rename or the auto-naming turn replaces the placeholder `name`.
    name_is_default: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )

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

    members: Mapped[list["ProjectMember"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True
    )


class ProjectMember(Base):
    """One user's explicit role on a project. Composite PK, no surrogate id.

    Always resolved through ``policy.effective_role`` rather than read
    directly, a membership row is only one input among several.
    """

    __tablename__ = "project_members"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[ProjectRole] = mapped_column(str_enum(ProjectRole), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )

    user: Mapped["User"] = relationship(foreign_keys=[user_id])
