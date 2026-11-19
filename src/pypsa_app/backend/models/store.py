"""The shared content store's pointer table."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    TIMESTAMP,
    BigInteger,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from pypsa_app.backend.models.base import Base, str_enum, utcnow


class StoreTier(enum.StrEnum):
    """Which audience a pointer is readable by, stored as a string."""

    PUBLIC = "public"


class StorePointer(Base):
    """Maps a store key, ``<name>`` or ``<name>/<relpath>``, to a blob in the bucket."""

    __tablename__ = "store_pointers"
    __table_args__ = (
        UniqueConstraint("tier", "key", name="uq_store_pointers_tier_key"),
        Index("ix_store_pointers_hash", "hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tier: Mapped[StoreTier] = mapped_column(str_enum(StoreTier), nullable=False)
    key: Mapped[str] = mapped_column(String(512), nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)
    size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # The run that wrote the pointer, kept when the run is deleted.
    producer_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )


class StoreName(Base):
    """One row per pointer name, so a file and a tree pointer of one name conflict."""

    __tablename__ = "store_names"
    __table_args__ = (
        UniqueConstraint("tier", "name", name="uq_store_names_tier_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tier: Mapped[StoreTier] = mapped_column(str_enum(StoreTier), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
