"""Writing and reading the usage ledger."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.models import LedgerEntry, LedgerKind, Meter


@dataclass(frozen=True)
class UsageTotal:
    user_id: uuid.UUID
    project_id: uuid.UUID | None
    meter: Meter | None
    resource: str | None
    unit: str | None
    quantity: Decimal
    amount: int


def _amount(quantity: Decimal, unit_price: Decimal) -> int:
    return -int((quantity * unit_price).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def record_usage(  # noqa: PLR0913
    db: Session,
    *,
    user_id: uuid.UUID,
    project_id: uuid.UUID | None,
    meter: Meter,
    resource: str | None,
    unit: str,
    quantity: Decimal,
    unit_price: Decimal,
    source_kind: str,
    source_id: str,
    source_part: str | None = None,
    detail: dict[str, Any] | None = None,
    watermark: Decimal | None = None,
) -> LedgerEntry | None:
    """Add a usage row to the session, not committed. Zero quantity writes nothing."""
    quantity = Decimal(quantity)
    if quantity == 0:
        return None
    unit_price = Decimal(unit_price)
    entry = LedgerEntry(
        user_id=user_id,
        project_id=project_id,
        kind=LedgerKind.USAGE,
        meter=meter,
        resource=resource,
        unit=unit,
        quantity=quantity,
        unit_price=unit_price,
        amount=_amount(quantity, unit_price),
        source_kind=source_kind,
        source_id=source_id,
        source_part=source_part,
        watermark=watermark,
        detail=detail,
    )
    db.add(entry)
    return entry


def record_sample(  # noqa: PLR0913
    db: Session,
    *,
    user_id: uuid.UUID,
    project_id: uuid.UUID | None,
    meter: Meter,
    resource: str | None,
    unit: str,
    unit_price: Decimal,
    source_kind: str,
    source_id: str,
    source_part: str | None,
    quantity: Decimal,
    watermark: Decimal,
) -> LedgerEntry | None:
    """Write the delta of a cumulative sample above the highest stored watermark.

    A sample at or below that watermark writes nothing, and so does a concurrent
    writer that won the unique index.
    """
    same_source = (
        LedgerEntry.source_kind == source_kind,
        LedgerEntry.source_id == source_id,
        LedgerEntry.source_part.is_(None)
        if source_part is None
        else LedgerEntry.source_part == source_part,
        LedgerEntry.watermark.is_not(None),
    )
    db.flush()
    top_mark = db.scalar(select(func.max(LedgerEntry.watermark)).where(*same_source))
    if top_mark is not None and watermark <= top_mark:
        return None
    written = db.scalar(select(func.sum(LedgerEntry.quantity)).where(*same_source))
    delta = Decimal(quantity) - (written or Decimal(0))
    try:
        with db.begin_nested():
            entry = record_usage(
                db,
                user_id=user_id,
                project_id=project_id,
                meter=meter,
                resource=resource,
                unit=unit,
                quantity=delta,
                unit_price=unit_price,
                source_kind=source_kind,
                source_id=source_id,
                source_part=source_part,
                watermark=Decimal(watermark),
            )
            if entry is not None:
                db.flush()
    except IntegrityError:
        return None
    return entry


def balance(db: Session, user_id: uuid.UUID) -> int:
    total = db.scalar(
        select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
            LedgerEntry.user_id == user_id
        )
    )
    return int(total or 0)


def usage(
    db: Session,
    *,
    user_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
    meter: Meter | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> list[UsageTotal]:
    """Usage totals per user, project, meter, resource, unit in [since, until)."""
    keys = (
        LedgerEntry.user_id,
        LedgerEntry.project_id,
        LedgerEntry.meter,
        LedgerEntry.resource,
        LedgerEntry.unit,
    )
    query = (
        select(*keys, func.sum(LedgerEntry.quantity), func.sum(LedgerEntry.amount))
        .where(LedgerEntry.kind == LedgerKind.USAGE)
        .group_by(*keys)
        .order_by(*keys)
    )
    if user_id is not None:
        query = query.where(LedgerEntry.user_id == user_id)
    if project_id is not None:
        query = query.where(LedgerEntry.project_id == project_id)
    if meter is not None:
        query = query.where(LedgerEntry.meter == meter)
    if since is not None:
        query = query.where(LedgerEntry.created_at >= since)
    if until is not None:
        query = query.where(LedgerEntry.created_at < until)
    return [
        UsageTotal(
            user_id=uid,
            project_id=pid,
            meter=m,
            resource=res,
            unit=u,
            quantity=Decimal(qty),
            amount=int(amt),
        )
        for uid, pid, m, res, u, qty, amt in db.execute(query)
    ]
