"""HTTP-seam tests for GET /admin/feedback: ratings and reports, filtered and paged."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.models import Feedback, User
from tests.support.users import add_user, admin_user, authenticate_as

T0 = datetime(2026, 1, 1, tzinfo=UTC).replace(tzinfo=None)


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"mode": "server"}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((admin_router, "/admin"),)


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def add_feedback(
    db: Session, user: User, kind: str, comment: str, age_days: int = 0
) -> Feedback:
    row = Feedback(
        user_id=user.id,
        kind=kind,
        comment=comment,
        context={},
        created_at=T0 + timedelta(days=age_days),
    )
    db.add(row)
    db.commit()
    return row


def test_member_is_refused_with_403(client: TestClient, db: Session) -> None:
    authenticate_as(client.app, add_user(db))

    assert client.get("/admin/feedback").status_code == 403


def test_lists_rows_across_users_newest_first_with_username(
    client: TestClient, db: Session
) -> None:
    alice, bob = add_user(db), add_user(db)
    add_feedback(db, alice, "bug", "old", 0)
    add_feedback(db, bob, "idea", "new", 1)
    authenticate_as(client.app, admin_user(db))

    res = client.get("/admin/feedback")

    assert res.status_code == 200
    rows = res.json()["data"]
    assert [(r["comment"], r["username"]) for r in rows] == [
        ("new", bob.username),
        ("old", alice.username),
    ]


def test_filters_by_kind(client: TestClient, db: Session) -> None:
    user = add_user(db)
    add_feedback(db, user, "bug", "b")
    add_feedback(db, user, "idea", "i")
    authenticate_as(client.app, admin_user(db))

    res = client.get(
        "/admin/feedback",
        params={"filter_q": '{"type": "in", "field": "kind", "values": ["bug"]}'},
    )

    assert res.status_code == 200
    assert [row["kind"] for row in res.json()["data"]] == ["bug"]


def test_after_keeps_only_newer_rows(client: TestClient, db: Session) -> None:
    user = add_user(db)
    add_feedback(db, user, "bug", "before", 0)
    add_feedback(db, user, "idea", "after", 2)
    authenticate_as(client.app, admin_user(db))

    res = client.get(
        "/admin/feedback", params={"after": (T0 + timedelta(days=1)).isoformat()}
    )

    assert res.status_code == 200
    assert [row["comment"] for row in res.json()["data"]] == ["after"]


def test_pages_with_offset_and_limit(client: TestClient, db: Session) -> None:
    user = add_user(db)
    for i in range(3):
        add_feedback(db, user, "bug", f"c{i}", i)
    authenticate_as(client.app, admin_user(db))

    res = client.get("/admin/feedback", params={"offset": 1, "limit": 1})

    assert res.status_code == 200
    body = res.json()
    assert body["meta"] == {"total": 3, "offset": 1, "limit": 1, "count": 1}
    assert [row["comment"] for row in body["data"]] == ["c1"]
