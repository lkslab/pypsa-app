"""Wallets, the monthly top-up and the budget gate."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import BudgetExhaustedError
from pypsa_app.backend.models import LedgerEntry, LedgerKind, Meter, Wallet
from pypsa_app.backend.services.metering import (
    admit,
    balance,
    format_amount,
    grant,
    overdraft,
    top_up,
    top_up_due,
    update_wallet,
    wallet_for,
)
from tests.support.settings import settings_override
from tests.support.users import add_user
from tests.support.worlds import *  # noqa: F403

JAN = datetime(2026, 1, 15, 12, tzinfo=UTC)
FEB = datetime(2026, 2, 1, tzinfo=UTC)


def _server(**overrides: object) -> None:
    settings_override(mode="server", **overrides)


def _rows(db: Session, kind: LedgerKind) -> list[LedgerEntry]:
    return list(db.scalars(select(LedgerEntry).where(LedgerEntry.kind == kind)))


def _spend(db: Session, user, micros: int) -> None:
    db.add(LedgerEntry(user_id=user.id, kind=LedgerKind.USAGE, amount=-micros))
    db.commit()


def test_creation_seeds_the_default_and_tops_up_once(db: Session) -> None:
    _server(billing_default_monthly_credit=5)
    user = add_user(db)
    wallet = wallet_for(db, user.id)
    again = wallet_for(db, user.id)
    db.commit()
    assert again.id == wallet.id
    assert wallet.monthly_credit == 5_000_000
    assert wallet.hard_limit is True
    assert [r.amount for r in _rows(db, LedgerKind.TOPUP)] == [5_000_000]
    assert balance(db, user.id) == 5_000_000


def test_a_wallet_without_a_default_has_no_credit(db: Session) -> None:
    _server(billing_default_monthly_credit=None)
    user = add_user(db)
    assert wallet_for(db, user.id).monthly_credit is None
    assert balance(db, user.id) == 0


def test_a_second_top_up_in_the_month_writes_nothing_and_the_next_month_refills(
    db: Session,
) -> None:
    user = add_user(db)
    wallet = wallet_for(db, user.id)
    update_wallet(db, user.id, {"monthly_credit": 10_000_000})
    assert top_up(db, wallet, JAN) is not None
    assert top_up(db, wallet, JAN) is None
    db.commit()
    _spend(db, user, 4_000_000)
    assert top_up(db, wallet, FEB) is not None
    db.commit()
    assert [r.amount for r in _rows(db, LedgerKind.TOPUP)] == [10_000_000, 4_000_000]
    assert balance(db, user.id) == 10_000_000


def test_a_balance_above_the_credit_writes_nothing(db: Session) -> None:
    user = add_user(db)
    wallet = wallet_for(db, user.id)
    update_wallet(db, user.id, {"monthly_credit": 1_000_000})
    grant(db, user.id, 5_000_000, actor_id=user.id, note="x")
    assert top_up(db, wallet, JAN) is None
    assert _rows(db, LedgerKind.TOPUP) == []


def test_top_up_due_tops_up_only_wallets_behind(db: Session) -> None:
    a, b, c = add_user(db), add_user(db), add_user(db)
    for u in (a, b, c):
        wallet_for(db, u.id)
    update_wallet(db, a.id, {"monthly_credit": 3_000_000})
    update_wallet(db, b.id, {"monthly_credit": 3_000_000})
    db.commit()
    assert top_up_due(db, JAN) == 2
    assert top_up_due(db, JAN) == 0
    assert balance(db, c.id) == 0
    assert db.scalar(select(Wallet.topup_month).where(Wallet.user_id == a.id)) == (
        JAN.date().replace(day=1)
    )


def test_a_grant_adds_to_the_balance(db: Session) -> None:
    admin, user = add_user(db), add_user(db)
    entry = grant(db, user.id, 2_500_000, actor_id=admin.id, note="beta")
    assert entry.kind == LedgerKind.GRANT
    assert entry.detail == {"by": str(admin.id), "note": "beta"}
    assert balance(db, user.id) == 2_500_000


def test_update_wallet_sets_and_clears_fields(db: Session) -> None:
    user = add_user(db)
    update_wallet(db, user.id, {"monthly_credit": 1_000_000, "hard_limit": False})
    wallet = wallet_for(db, user.id)
    assert (wallet.monthly_credit, wallet.hard_limit) == (1_000_000, False)
    update_wallet(db, user.id, {"monthly_credit": None})
    assert (wallet.monthly_credit, wallet.hard_limit) == (None, False)


def test_admit_passes_with_billing_off(db: Session) -> None:
    _server(billing_enabled=False)
    admit(db, add_user(db), Meter.LLM)


@pytest.mark.parametrize("spent", [0, 1_230_000])
def test_admit_refuses_a_hard_wallet_at_zero_and_below(db: Session, spent: int) -> None:
    _server(billing_enabled=True)
    user = add_user(db)
    _spend(db, user, spent)
    with pytest.raises(BudgetExhaustedError) as err:
        admit(db, user, Meter.LLM)
    assert err.value.status_code == 402
    assert format_amount(-spent) in err.value.detail


def test_admit_passes_with_credit_and_a_soft_wallet(db: Session, caplog) -> None:
    _server(billing_enabled=True)
    funded, soft = add_user(db), add_user(db)
    grant(db, funded.id, 1, actor_id=funded.id, note="x")
    admit(db, funded, Meter.LLM)
    update_wallet(db, soft.id, {"hard_limit": False})
    with caplog.at_level("WARNING"):
        admit(db, soft, Meter.COMPUTE)
    assert "soft limit" in caplog.text


def test_overdraft_has_three_states(db: Session) -> None:
    hard, soft = add_user(db), add_user(db)
    _server(billing_enabled=False)
    _spend(db, hard, 1)
    assert overdraft(db, hard.id) == "none"
    _server(billing_enabled=True)
    assert overdraft(db, hard.id) == "hard"
    update_wallet(db, soft.id, {"hard_limit": False})
    assert overdraft(db, soft.id) == "none"
    _spend(db, soft, 1)
    assert overdraft(db, soft.id) == "soft"


def test_overdraft_reads_the_balance_after_the_first_top_up(db: Session) -> None:
    user = add_user(db)
    _server(billing_enabled=False, billing_default_monthly_credit=5)
    _spend(db, user, 1)
    _server(billing_enabled=True, billing_default_monthly_credit=5)
    assert overdraft(db, user.id) == "none"


def test_format_amount_uses_the_billing_currency() -> None:
    settings_override(billing_currency="EUR")
    assert format_amount(-1_234_567) == "-1.23 EUR"
    assert format_amount(0) == "0.00 EUR"
