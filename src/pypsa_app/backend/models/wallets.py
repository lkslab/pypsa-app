"""Wallets, the credit rules behind a user's ledger balance."""

import enum
import uuid
from datetime import date, datetime

from sqlalchemy import (
    TIMESTAMP,
    BigInteger,
    Boolean,
    Date,
    ForeignKey,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from pypsa_app.backend.models.base import Base, str_enum, utcnow


class HolderKind(enum.StrEnum):
    USER = "user"


class Wallet(Base):
    """A holder's credit rules. The balance has no column, it is the ledger sum."""

    __tablename__ = "wallets"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
    holder_kind: Mapped[HolderKind] = mapped_column(
        str_enum(HolderKind), default=HolderKind.USER, nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    # Micro-units topped up to each month, null for no monthly credit.
    monthly_credit: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    hard_limit: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    # First day of the last month that received a top-up.
    topup_month: Mapped[date | None] = mapped_column(Date, nullable=True)
