"""Board entries: the figures a user pinned or hid on a record's board."""

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    TIMESTAMP,
    ForeignKey,
    Index,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func, text

from pypsa_app.backend.models.base import Base, str_enum, utcnow


class EntryOrigin(enum.StrEnum):
    """How an entry came to be, stored as a string."""

    ASKED = "asked"
    ADJUSTED = "adjusted"
    ADDED = "added"


class BoardEntry(Base):
    """One stored change to a board: an added, adjusted or hidden figure.

    A row with a ``slug`` overrides that catalogue slot (no ``definition`` hides
    it). A row without one is appended after the catalogue.
    """

    __tablename__ = "board_entries"
    __table_args__ = (
        Index(
            "uq_board_entries_slug",
            "project_id",
            "scope_kind",
            "scope_id",
            "slug",
            unique=True,
            sqlite_where=text("slug IS NOT NULL"),
            postgresql_where=text("slug IS NOT NULL"),
        ),
        Index(
            "uq_board_entries_fingerprint",
            "project_id",
            "scope_kind",
            "scope_id",
            "fingerprint",
            unique=True,
            sqlite_where=text("fingerprint IS NOT NULL"),
            postgresql_where=text("fingerprint IS NOT NULL"),
        ),
        Index("ix_board_entries_scope", "project_id", "scope_kind", "scope_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    scope_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_id: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(nullable=False)
    slug: Mapped[str | None] = mapped_column(String, nullable=True)
    definition: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    origin: Mapped[EntryOrigin] = mapped_column(str_enum(EntryOrigin), nullable=False)
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_messages.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
