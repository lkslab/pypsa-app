"""Assemble the usage API responses from the ledger queries."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import Meter, Project, User, Wallet, utcnow
from pypsa_app.backend.schemas.usage import (
    AdminUsageResponse,
    AdminUserUsage,
    DailyUsage,
    MeterUsage,
    MeUsageResponse,
    MeWalletResponse,
    ProjectUsage,
    ResourceUsage,
)
from pypsa_app.backend.services.metering import prices
from pypsa_app.backend.services.metering.ledger import UsageTotal, balance, usage
from pypsa_app.backend.services.metering.queries import (
    balances,
    daily_usage,
    first_usage_month,
    month_bounds,
    project_usage,
    user_usage,
)
from pypsa_app.backend.services.metering.wallets import wallet_for
from pypsa_app.backend.settings import current


def parse_month(value: str | None, now: datetime) -> date:
    """The first of the `YYYY-MM` month, the one of `now` when absent."""
    if value is None:
        return date(now.year, now.month, 1)
    year, month = value.split("-")
    return date(int(year), int(month), 1)


def _label(month: date) -> str:
    return f"{month.year:04d}-{month.month:02d}"


def me_wallet(db: Session, user: User) -> MeWalletResponse:
    """The user's wallet, created on first read, when gating is on."""
    settings = current()
    if not settings.billing_enabled:
        return MeWalletResponse(currency=settings.billing_currency, gating=False)
    wallet = wallet_for(db, user.id)
    db.commit()
    return MeWalletResponse(
        currency=settings.billing_currency,
        gating=True,
        balance=balance(db, user.id),
        monthly_credit=wallet.monthly_credit,
        hard_limit=wallet.hard_limit,
        next_top_up=None
        if wallet.monthly_credit is None
        else month_bounds(parse_month(None, utcnow()))[1].date(),
    )


def _meters(db: Session, user_id: uuid.UUID, month: date) -> list[MeterUsage]:
    since, until = month_bounds(month)
    rows: dict[Meter, list[UsageTotal]] = {}
    for row in usage(db, user_id=user_id, since=since, until=until):
        if row.meter is not None:
            rows.setdefault(row.meter, []).append(row)
    meters = []
    for meter, group in rows.items():
        qty: dict[tuple[str | None, str | None], Decimal] = {}
        amt: dict[tuple[str | None, str | None], int] = {}
        for row in group:
            key = (row.resource, row.unit)
            qty[key] = qty.get(key, Decimal(0)) + row.quantity
            amt[key] = amt.get(key, 0) - row.amount
        units = {unit for _, unit in qty}
        meters.append(
            MeterUsage(
                meter=meter,
                unit=units.pop() if len(units) == 1 else None,
                quantity=float(sum(qty.values())),
                amount=sum(amt.values()),
                resources=[
                    ResourceUsage(
                        resource=resource,
                        unit=unit,
                        quantity=float(qty[resource, unit]),
                        amount=amt[resource, unit],
                    )
                    for resource, unit in qty
                ],
            )
        )
    return meters


def _projects(db: Session, user_id: uuid.UUID, month: date) -> list[ProjectUsage]:
    spends = project_usage(db, month, user_id=user_id)
    ids = {s.project_id for s in spends if s.project_id is not None}
    names = (
        dict(
            db.execute(select(Project.id, Project.name).where(Project.id.in_(ids)))
            .tuples()
            .all()
        )
        if ids
        else {}
    )
    return [
        ProjectUsage(
            project_id=s.project_id if s.project_id in names else None,
            project_name=names.get(s.project_id) if s.project_id else None,
            amount=s.spend,
            runs=s.runs,
            sessions=s.sessions,
        )
        for s in spends
    ]


def _daily(db: Session, month: date, user_id: uuid.UUID | None) -> list[DailyUsage]:
    return [
        DailyUsage(day=d.day, meter=d.meter, quantity=float(d.quantity), amount=d.spend)
        for d in daily_usage(db, month, user_id=user_id)
    ]


def me_usage(db: Session, user: User, month: date) -> MeUsageResponse:
    """The user's spend in one month by meter, resource, project and day."""
    meters = _meters(db, user.id, month)
    first = first_usage_month(db, user_id=user.id)
    return MeUsageResponse(
        month=_label(month),
        currency=current().billing_currency,
        priced=prices.any_priced(),
        total=sum(m.amount for m in meters),
        meters=meters,
        projects=_projects(db, user.id, month),
        daily=_daily(db, month, user.id),
        first_month=None if first is None else _label(first),
    )


def admin_usage(db: Session, month: date) -> AdminUsageResponse:
    """Instance spend in one month, with a row per user. Creates no wallet."""
    by_user: dict[uuid.UUID, dict[Meter, int]] = {}
    for row in user_usage(db, month):
        by_user.setdefault(row.user_id, {})[row.meter] = row.spend
    wallets = {w.user_id: w for w in db.scalars(select(Wallet))}
    held = balances(db)
    rows = [
        AdminUserUsage(
            user_id=user_id,
            username=username,
            balance=held.get(user_id, 0),
            monthly_credit=wallet.monthly_credit if wallet else None,
            hard_limit=wallet.hard_limit if wallet else None,
            by_meter=by_user.get(user_id, {}),
            total=sum(by_user.get(user_id, {}).values()),
        )
        for user_id, username in db.execute(select(User.id, User.username)).tuples()
        for wallet in [wallets.get(user_id)]
    ]
    rows.sort(key=lambda r: (-r.total, r.username))
    first = first_usage_month(db, user_id=None)
    return AdminUsageResponse(
        month=_label(month),
        first_month=None if first is None else _label(first),
        currency=current().billing_currency,
        priced=prices.any_priced(),
        total=sum(r.total for r in rows),
        outstanding_credit=sum(b for b in held.values() if b > 0),
        daily=_daily(db, month, None),
        users=rows,
    )
