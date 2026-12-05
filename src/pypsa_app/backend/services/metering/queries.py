"""Month, source and user queries over the ledger.

Spend queries read ``usage`` rows only and return spend as a positive int, the
negated sum of ``amount``, so credits never count.
"""

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import AgentMessage, LedgerEntry, LedgerKind, Meter

_USAGE = LedgerEntry.kind == LedgerKind.USAGE


@dataclass(frozen=True)
class DaySpend:
    day: date
    meter: Meter
    quantity: Decimal
    spend: int


@dataclass(frozen=True)
class ProjectSpend:
    project_id: uuid.UUID | None
    spend: int
    runs: int
    sessions: int


@dataclass(frozen=True)
class UserMeterSpend:
    user_id: uuid.UUID
    meter: Meter
    spend: int


def month_bounds(month: date) -> tuple[datetime, datetime]:
    """Naive-UTC ``[first of month, first of next month)``, as ``created_at`` is."""
    start = datetime(month.year, month.month, 1, tzinfo=UTC)
    end = (start + timedelta(days=32)).replace(day=1)
    return start.replace(tzinfo=None), end.replace(tzinfo=None)


def _in_month(month: date) -> tuple[ColumnElement[bool], ...]:
    start, end = month_bounds(month)
    return (_USAGE, LedgerEntry.created_at >= start, LedgerEntry.created_at < end)


def _spend(total: int | Decimal | None) -> int:
    return -int(total or 0)


def daily_usage(
    db: Session, month: date, *, user_id: uuid.UUID | None = None
) -> list[DaySpend]:
    """Sparse spend per day and meter, ordered by (day, meter)."""
    day = func.date(LedgerEntry.created_at)
    query = (
        select(
            day,
            LedgerEntry.meter,
            func.sum(LedgerEntry.quantity),
            func.sum(LedgerEntry.amount),
        )
        .where(*_in_month(month))
        .group_by(day, LedgerEntry.meter)
        .order_by(day, LedgerEntry.meter)
    )
    if user_id is not None:
        query = query.where(LedgerEntry.user_id == user_id)
    return [
        # sqlite returns the date as a string, postgres as a date.
        DaySpend(
            d if isinstance(d, date) else date.fromisoformat(d),
            meter,
            Decimal(quantity),
            _spend(total),
        )
        for d, meter, quantity, total in db.execute(query)
    ]


def _source_costs(
    db: Session, kind: str, ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, int]:
    if not ids:
        return {}
    rows = db.execute(
        select(LedgerEntry.source_id, func.sum(LedgerEntry.amount))
        .where(
            _USAGE,
            LedgerEntry.source_kind == kind,
            LedgerEntry.source_id.in_([str(i) for i in ids]),
        )
        .group_by(LedgerEntry.source_id)
    )
    return {uuid.UUID(source): _spend(total) for source, total in rows}


def message_costs(
    db: Session, message_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """Spend per message, only messages with usage rows get a key."""
    return _source_costs(db, "message", message_ids)


def project_usage(
    db: Session, month: date, *, user_id: uuid.UUID
) -> list[ProjectSpend]:
    """A user's month per project, highest spend first."""
    where = (*_in_month(month), LedgerEntry.user_id == user_id)
    spend: dict[uuid.UUID | None, int] = {
        project_id: _spend(total)
        for project_id, total in db.execute(
            select(LedgerEntry.project_id, func.sum(LedgerEntry.amount))
            .where(*where)
            .group_by(LedgerEntry.project_id)
        )
    }
    runs: dict[uuid.UUID | None, set[str]] = {}
    messages: dict[uuid.UUID | None, set[uuid.UUID]] = {}
    pairs = db.execute(
        select(LedgerEntry.project_id, LedgerEntry.source_kind, LedgerEntry.source_id)
        .where(*where, LedgerEntry.source_kind.in_(("run", "message")))
        .distinct()
    )
    for project_id, kind, source_id in pairs:
        if kind == "run":
            runs.setdefault(project_id, set()).add(source_id)
        else:
            messages.setdefault(project_id, set()).add(uuid.UUID(source_id))
    message_ids = {m for ids in messages.values() for m in ids}
    session_of: dict[uuid.UUID, uuid.UUID] = {}
    if message_ids:
        session_of = dict(
            db.execute(
                select(AgentMessage.id, AgentMessage.session_id).where(
                    AgentMessage.id.in_(message_ids)
                )
            )
            .tuples()
            .all()
        )
    result = [
        ProjectSpend(
            project_id,
            total,
            len(runs.get(project_id, ())),
            len(
                {session_of[m] for m in messages.get(project_id, ()) if m in session_of}
            ),
        )
        for project_id, total in spend.items()
    ]
    return sorted(result, key=lambda p: p.spend, reverse=True)


def user_usage(db: Session, month: date) -> list[UserMeterSpend]:
    """One row per user and meter over all users."""
    rows = db.execute(
        select(LedgerEntry.user_id, LedgerEntry.meter, func.sum(LedgerEntry.amount))
        .where(*_in_month(month))
        .group_by(LedgerEntry.user_id, LedgerEntry.meter)
        .order_by(LedgerEntry.user_id, LedgerEntry.meter)
    )
    return [UserMeterSpend(user, meter, _spend(total)) for user, meter, total in rows]


def first_usage_month(db: Session, *, user_id: uuid.UUID | None = None) -> date | None:
    """The first of the month holding the earliest usage row."""
    query = select(func.min(LedgerEntry.created_at)).where(_USAGE)
    if user_id is not None:
        query = query.where(LedgerEntry.user_id == user_id)
    first = db.scalar(query)
    return None if first is None else date(first.year, first.month, 1)


def balances(
    db: Session, user_ids: Collection[uuid.UUID] | None = None
) -> dict[uuid.UUID, int]:
    """The signed ledger sum per user, all kinds. Never creates a wallet."""
    query = select(LedgerEntry.user_id, func.sum(LedgerEntry.amount)).group_by(
        LedgerEntry.user_id
    )
    if user_ids is not None:
        query = query.where(LedgerEntry.user_id.in_(user_ids))
    return {user: int(total) for user, total in db.execute(query)}
