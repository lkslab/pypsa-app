"""Users, roles, permissions and federated identities."""

import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    TIMESTAMP,
    ForeignKey,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
)
from sqlalchemy.sql import func

from pypsa_app.backend.models.base import Base, str_enum


class UserRole(enum.StrEnum):
    """A user's instance-wide admin role, distinct from account status.

    A disabled admin still carries the ADMIN role, it just cannot sign in.
    """

    ADMIN = "admin"
    MEMBER = "member"


class UserStatus(enum.StrEnum):
    """A user account's lifecycle state, independent of its role."""

    PENDING = "pending"
    ACTIVE = "active"
    DISABLED = "disabled"


class Permission(enum.StrEnum):
    """The instance-admin capabilities, named resource:action.

    Project-level authorization is a separate, project-scoped concern layered
    on top of these.
    """

    USERS_MANAGE = "users:manage"
    BACKENDS_MANAGE = "backends:manage"
    SYSTEM_MANAGE = "system:manage"
    PROJECTS_MANAGE_ALL = "projects:manage_all"


class User(Base):
    __tablename__ = "users"

    # Primary key
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)

    # User profile
    username: Mapped[str] = mapped_column(String(255), unique=True)
    email: Mapped[str | None] = mapped_column(String(255), unique=True, index=True)
    avatar_url: Mapped[str | None] = mapped_column(String(512))

    # Argon2id hash for internal accounts. Null for the system user.
    password_hash: Mapped[str | None] = mapped_column(String(255))

    # Timestamps
    created_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP, server_default=func.now()
    )
    last_login: Mapped[datetime | None] = mapped_column(TIMESTAMP)

    # Role is used for permissions
    role: Mapped[UserRole] = mapped_column(
        str_enum(UserRole, "user_role"),
        default=UserRole.MEMBER,
        nullable=False,
        index=True,
    )
    # Account lifecycle, independent of role. Gates sign-in, not what an
    # active user is allowed to do.
    status: Mapped[UserStatus] = mapped_column(
        str_enum(UserStatus, "user_status"),
        default=UserStatus.PENDING,
        nullable=False,
        index=True,
    )

    def update_last_login(self) -> None:
        """Update last login timestamp to current time"""
        self.last_login = datetime.now(UTC)


class FederatedIdentity(Base):
    """Maps one OIDC provider identity to a user.

    Exact match on (issuer, subject).
    """

    __tablename__ = "federated_identities"
    __table_args__ = (
        UniqueConstraint(
            "issuer", "subject", name="uq_federated_identity_issuer_subject"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )
    issuer: Mapped[str] = mapped_column(String(512))
    subject: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP, server_default=func.now()
    )
    last_login: Mapped[datetime | None] = mapped_column(TIMESTAMP)
