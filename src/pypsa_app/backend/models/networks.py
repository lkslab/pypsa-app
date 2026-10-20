"""Conversion verdicts on a project's network source files."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import TIMESTAMP, BigInteger, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import false

from pypsa_app.backend.models.base import Base, str_enum


class VerdictKind(enum.StrEnum):
    FAILED = "failed"
    NOT_NETWORK = "not_network"


class SourceOrigin(enum.StrEnum):
    CONVERTED = "converted"
    UPLOAD = "upload"


class NetworkSourceVerdict(Base):
    """Why a source file is not listed as converting, valid for one stat of it.

    `not_network` is a header check that refused the file; `failed` is a
    conversion that raised, with the client-facing `detail`, `transient` when
    it may pass on a retry. Composite PK on `(project_id, path)`, no surrogate id.
    """

    __tablename__ = "network_source_verdicts"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    path: Mapped[str] = mapped_column(String(1024), primary_key=True)
    size: Mapped[int] = mapped_column(BigInteger)
    mtime_ns: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[VerdictKind] = mapped_column(str_enum(VerdictKind))
    # The origin a retry restores, since a failed conversion discards the
    # stamped record that carried it.
    origin: Mapped[SourceOrigin] = mapped_column(
        str_enum(SourceOrigin), default=SourceOrigin.CONVERTED
    )
    detail: Mapped[str | None] = mapped_column(Text, default=None)
    # A transient failure lists as converting and is queued again from
    # `retry_at` (database clock), `attempts` conversions in.
    transient: Mapped[bool] = mapped_column(default=False, server_default=false())
    attempts: Mapped[int] = mapped_column(default=1, server_default="1")
    retry_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, default=None)
