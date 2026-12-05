"""The current user's wallet and usage routes."""

# ruff: noqa: DTZ001

from datetime import date, datetime
from decimal import Decimal

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.me import router as me_router
from pypsa_app.backend.models import (
    LedgerEntry,
    LedgerKind,
    Meter,
    Project,
    User,
    Wallet,
    utcnow,
)
from tests.support.settings import settings_override
from tests.support.users import add_user, admin_user, authenticate_as


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((me_router, "/me"),)


def _row(
    db: Session,
    user: User,
    amount: int,
    at: datetime,
    *,
    kind: LedgerKind = LedgerKind.USAGE,
    meter: Meter | None = Meter.LLM,
    resource: str | None = "model-a",
    unit: str | None = "tokens",
    project: Project | None = None,
) -> None:
    db.add(
        LedgerEntry(
            user_id=user.id,
            project_id=project.id if project else None,
            kind=kind,
            meter=meter,
            resource=resource,
            unit=unit,
            amount=amount,
            quantity=Decimal(10),
            created_at=at,
        )
    )
    db.commit()


def test_wallet_is_created_with_balance_and_next_top_up(
    app: FastAPI, db: Session
) -> None:
    settings_override(
        mode="server", billing_enabled=True, billing_default_monthly_credit=5
    )
    user = add_user(db)
    authenticate_as(app, user)

    body = TestClient(app).get("/me/wallet").json()

    now = utcnow()
    first_next = date(now.year + now.month // 12, now.month % 12 + 1, 1)
    assert body["gating"] is True
    assert body["balance"] == 5_000_000
    assert body["monthly_credit"] == 5_000_000
    assert body["hard_limit"] is True
    assert body["next_top_up"] == first_next.isoformat()
    assert db.query(Wallet).filter_by(user_id=user.id).count() == 1


def test_wallet_with_gating_off_is_currency_only(app: FastAPI, db: Session) -> None:
    settings_override(mode="server", billing_enabled=False)
    user = add_user(db)
    authenticate_as(app, user)

    body = TestClient(app).get("/me/wallet").json()

    assert body["gating"] is False
    assert body["balance"] is None
    assert body["monthly_credit"] is None
    assert body["hard_limit"] is None
    assert body["next_top_up"] is None
    assert db.query(Wallet).count() == 0


def test_wallet_in_local_mode_is_gating_off(app: FastAPI, db: Session) -> None:
    authenticate_as(app, admin_user(db))

    body = TestClient(app).get("/me/wallet").json()

    assert body["gating"] is False
    assert body["balance"] is None


def test_usage_for_a_member(app: FastAPI, db: Session) -> None:
    settings_override(
        mode="server", billing_llm_prices={"model-a": {"input": 1, "output": 1}}
    )
    user = add_user(db)
    project = Project(name="Grid")
    db.add(project)
    db.commit()
    _row(db, user, -300, datetime(2026, 3, 5, 10), project=project)
    _row(db, user, -200, datetime(2026, 3, 6, 10), resource="model-b", project=project)
    _row(db, user, -50, datetime(2026, 3, 6, 11), meter=Meter.EXEC, resource="local")
    _row(db, user, -999, datetime(2026, 2, 6, 11))
    authenticate_as(app, user)

    body = TestClient(app).get("/me/usage?month=2026-03").json()

    assert body["month"] == "2026-03"
    assert body["priced"] is True
    assert body["total"] == 550
    by_meter = {m["meter"]: m for m in body["meters"]}
    assert by_meter["llm"]["amount"] == 500
    assert by_meter["llm"]["unit"] == "tokens"
    assert {r["resource"]: r["amount"] for r in by_meter["llm"]["resources"]} == {
        "model-a": 300,
        "model-b": 200,
    }
    assert {p["project_name"]: p["amount"] for p in body["projects"]} == {
        "Grid": 500,
        None: 50,
    }
    assert sum(d["amount"] for d in body["daily"]) == 550
    assert body["first_month"] == "2026-02"


def test_usage_excludes_credit_rows(app: FastAPI, db: Session) -> None:
    settings_override(mode="server")
    user = add_user(db)
    at = datetime(2026, 3, 5, 10)
    _row(db, user, 1_000, at, kind=LedgerKind.GRANT, meter=None)
    _row(db, user, -40, at)
    authenticate_as(app, user)

    body = TestClient(app).get("/me/usage?month=2026-03").json()

    assert body["total"] == 40


def test_usage_rejects_a_malformed_month(app: FastAPI, db: Session) -> None:
    settings_override(mode="server")
    authenticate_as(app, add_user(db))

    assert TestClient(app).get("/me/usage?month=2026-13").status_code == 422


def test_usage_of_a_future_month_is_empty(app: FastAPI, db: Session) -> None:
    settings_override(mode="server")
    authenticate_as(app, add_user(db))

    body = TestClient(app).get("/me/usage?month=2099-01").json()

    assert body["total"] == 0
    assert body["meters"] == []
    assert body["first_month"] is None


def test_usage_in_local_mode_is_the_system_users(app: FastAPI, db: Session) -> None:
    system = admin_user(db)
    _row(db, system, -70, datetime(2026, 3, 5, 10))
    authenticate_as(app, system)

    body = TestClient(app).get("/me/usage?month=2026-03").json()

    assert body["total"] == 70
