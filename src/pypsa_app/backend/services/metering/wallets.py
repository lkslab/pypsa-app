"""Wallets, monthly top-ups and the budget gate over the ledger balance."""

import logging
import uuid
from collections.abc import Mapping
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, Literal, cast

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import BudgetExhaustedError
from pypsa_app.backend.models import (
    LedgerEntry,
    LedgerKind,
    Meter,
    User,
    Wallet,
    utcnow,
)
from pypsa_app.backend.schemas.wallets import WalletResponse
from pypsa_app.backend.services.metering.ledger import balance
from pypsa_app.backend.settings import current

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult

logger = logging.getLogger(__name__)

_MICRO = 1_000_000


def format_amount(micros: int) -> str:
    """`micros` in the billing currency to two decimals."""
    value = (Decimal(micros) / _MICRO).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return f"{value} {current().billing_currency}"


def _month_start(now: datetime) -> date:
    return date(now.year, now.month, 1)


def wallet_for(db: Session, user_id: uuid.UUID) -> Wallet:
    """The user's wallet, created with the default monthly credit on first need."""
    wallet = db.scalar(select(Wallet).where(Wallet.user_id == user_id))
    if wallet is not None:
        return wallet
    default = current().billing_default_monthly_credit
    try:
        with db.begin_nested():
            wallet = Wallet(
                user_id=user_id,
                monthly_credit=None if default is None else round(default * _MICRO),
            )
            db.add(wallet)
    except IntegrityError:
        # A concurrent request created it first.
        return db.scalars(select(Wallet).where(Wallet.user_id == user_id)).one()
    top_up(db, wallet, utcnow())
    db.flush()  # sessions do not autoflush, and callers read the balance next
    return wallet


def top_up(db: Session, wallet: Wallet, now: datetime) -> LedgerEntry | None:
    """Raise the balance to the monthly credit once per month, never lowering it."""
    credit = wallet.monthly_credit
    if credit is None:
        return None
    month = _month_start(now)
    claimed = db.execute(
        update(Wallet)
        .where(
            Wallet.id == wallet.id,
            or_(Wallet.topup_month.is_(None), Wallet.topup_month < month),
        )
        .values(topup_month=month)
        .execution_options(synchronize_session=False)
    )
    if cast("CursorResult[Any]", claimed).rowcount != 1:
        return None
    db.expire(wallet, ["topup_month"])
    amount = max(0, credit - balance(db, wallet.user_id))
    if amount == 0:
        return None
    entry = LedgerEntry(user_id=wallet.user_id, kind=LedgerKind.TOPUP, amount=amount)
    db.add(entry)
    return entry


def top_up_due(db: Session, now: datetime) -> int:
    """Top up every wallet whose month is behind, and return the rows written."""
    month = _month_start(now)
    wallets = db.scalars(
        select(Wallet).where(
            Wallet.monthly_credit.is_not(None),
            or_(Wallet.topup_month.is_(None), Wallet.topup_month < month),
        )
    ).all()
    written = sum(top_up(db, wallet, now) is not None for wallet in wallets)
    db.commit()
    return written


def grant(
    db: Session, user_id: uuid.UUID, amount: int, *, actor_id: uuid.UUID, note: str
) -> LedgerEntry:
    """Credit `amount` micro-units to the user, committed."""
    if amount <= 0:
        msg = "a grant amount must be positive"
        raise ValueError(msg)
    entry = LedgerEntry(
        user_id=user_id,
        kind=LedgerKind.GRANT,
        amount=amount,
        detail={"by": str(actor_id), "note": note},
    )
    db.add(entry)
    db.commit()
    return entry


def update_wallet(db: Session, user_id: uuid.UUID, fields: Mapping[str, Any]) -> Wallet:
    """Set `monthly_credit` (None clears it) and `hard_limit` where given, committed."""
    wallet = wallet_for(db, user_id)
    if "monthly_credit" in fields:
        wallet.monthly_credit = fields["monthly_credit"]
    if "hard_limit" in fields:
        wallet.hard_limit = fields["hard_limit"]
    db.commit()
    return wallet


def wallet_response(db: Session, user_id: uuid.UUID) -> WalletResponse:
    """The user's wallet and balance, created on first need and committed."""
    wallet = wallet_for(db, user_id)
    db.commit()
    return WalletResponse(
        user_id=user_id,
        holder_kind=wallet.holder_kind,
        balance=balance(db, user_id),
        monthly_credit=wallet.monthly_credit,
        hard_limit=wallet.hard_limit,
        currency=current().billing_currency,
    )


def admit(db: Session, user: User, meter: Meter) -> None:
    """Refuse a hard-limit wallet with no credit left. A no-op while billing is off."""
    if not current().billing_enabled:
        return
    wallet = wallet_for(db, user.id)
    funds = balance(db, user.id)
    if funds > 0:
        return
    if wallet.hard_limit:
        msg = f"Your balance is {format_amount(funds)}; ask an admin for credit."
        raise BudgetExhaustedError(msg)
    logger.warning(
        "user %s admitted on the %s meter at balance %s (soft limit)",
        user.id,
        meter,
        format_amount(funds),
    )


def overdraft(db: Session, user_id: uuid.UUID) -> Literal["none", "soft", "hard"]:
    """Whether the wallet is below zero, and under which limit."""
    if not current().billing_enabled:
        return "none"
    wallet = wallet_for(db, user_id)  # may top up, so read the balance after
    if balance(db, user_id) >= 0:
        return "none"
    return "hard" if wallet.hard_limit else "soft"


def patch_wallet(
    db: Session, user_id: uuid.UUID, fields: Mapping[str, Any]
) -> WalletResponse:
    """Apply the given fields, skipping a null `hard_limit`, and return the wallet."""
    fields = dict(fields)
    if fields.get("hard_limit") is None:
        fields.pop("hard_limit", None)
    update_wallet(db, user_id, fields)
    return wallet_response(db, user_id)


def grant_credit(
    db: Session, user_id: uuid.UUID, amount: int, *, actor_id: uuid.UUID, note: str
) -> WalletResponse:
    """Credit the wallet, created first so its top-up precedes the grant."""
    wallet_response(db, user_id)
    grant(db, user_id, amount, actor_id=actor_id, note=note)
    return wallet_response(db, user_id)
