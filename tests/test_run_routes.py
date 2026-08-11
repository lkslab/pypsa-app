"""The run routes end-to-end, on the same 401/403/404 ladder as networks.

Runs are seeded in a terminal status so the detail route does not try to sync
from a Snakedispatch backend that does not exist in a test.
"""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    UserRole,
    Visibility,
)


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((runs_router, "/runs"))


def add_user(db: Session, role: UserRole = UserRole.USER) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role)
    db.add(user)
    db.commit()
    return user


def backend(db: Session) -> SnakedispatchBackend:
    """One shared backend row: RunSummary serializes it as required."""
    existing = db.scalar(select(SnakedispatchBackend))
    if existing:
        return existing
    b = SnakedispatchBackend(name="local", url="http://backend.invalid")
    db.add(b)
    db.commit()
    return b


def add_run(
    db: Session,
    owner: User,
    visibility: Visibility = Visibility.PRIVATE,
    workflow: str = "pypsa-eur",
) -> Run:
    run = Run(
        job_id=uuid.uuid4(),
        user_id=owner.id,
        backend_id=backend(db).id,
        workflow=workflow,
        status=RunStatus.COMPLETED,
        visibility=visibility,
    )
    db.add(run)
    db.commit()
    return run


def authenticate_as(app: FastAPI, user: User) -> None:
    user_id = user.id

    async def _override() -> User:
        with new_session() as session:
            return session.get(User, user_id)

    app.dependency_overrides[get_current_user_optional] = _override


def anonymous(app: FastAPI) -> None:
    async def _none() -> None:
        return None

    app.dependency_overrides[get_current_user_optional] = _none


def admin_user(db: Session) -> User:
    return db.scalar(select(User).where(User.username == "system"))


def test_list_runs_shape(app: FastAPI, db: Session) -> None:
    run = add_run(db, admin_user(db))

    res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    body = res.json()
    assert [r["id"] for r in body["data"]] == [str(run.job_id)]
    assert body["meta"]["total"] == 1
    assert body["meta"]["statuses"] == ["COMPLETED"]
    assert body["meta"]["workflows"] == ["pypsa-eur"]


def test_list_hides_other_users_private_runs(app: FastAPI, db: Session) -> None:
    stranger = add_user(db)
    add_run(db, stranger, Visibility.PRIVATE, workflow="theirs-private")
    add_run(db, stranger, Visibility.PUBLIC, workflow="theirs-public")
    caller = add_user(db)
    add_run(db, caller, Visibility.PRIVATE, workflow="mine")
    authenticate_as(app, caller)

    res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    body = res.json()
    assert {r["workflow"] for r in body["data"]} == {"theirs-public", "mine"}
    # The filter dropdowns are scoped by the same predicate as the rows.
    assert set(body["meta"]["workflows"]) == {"theirs-public", "mine"}


def test_get_own_run(app: FastAPI, db: Session) -> None:
    run = add_run(db, admin_user(db))

    res = TestClient(app).get(f"/runs/{run.job_id}")

    assert res.status_code == 200
    body = res.json()
    assert body["id"] == str(run.job_id)
    assert body["status"] == "COMPLETED"
    assert body["owner"]["username"] == "system"
    assert body["backend"]["name"] == "local"
    assert body["networks"] == []


def test_unknown_run_is_404(app: FastAPI) -> None:
    res = TestClient(app).get(f"/runs/{uuid.uuid4()}")

    assert res.status_code == 404


def test_other_users_private_run_is_404_not_403(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db), Visibility.PRIVATE)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/runs/{run.job_id}")

    assert res.status_code == 404


def test_other_users_public_run_is_readable(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db), Visibility.PUBLIC)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/runs/{run.job_id}")

    assert res.status_code == 200


def test_owner_updates_visibility(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    run = add_run(db, owner)
    authenticate_as(app, owner)

    res = TestClient(app).patch(f"/runs/{run.job_id}", json={"visibility": "public"})

    assert res.status_code == 200
    db.refresh(run)
    assert run.visibility == Visibility.PUBLIC


def test_public_run_is_not_writable_by_a_stranger(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db), Visibility.PUBLIC)
    authenticate_as(app, add_user(db))

    res = TestClient(app).patch(f"/runs/{run.job_id}", json={"visibility": "private"})

    assert res.status_code == 404
    db.refresh(run)
    assert run.visibility == Visibility.PUBLIC


def test_user_without_backends_sees_an_empty_list(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/runs/backends")

    assert res.status_code == 200
    assert res.json() == []


def test_anonymous_gets_401(app: FastAPI, db: Session) -> None:
    run = add_run(db, admin_user(db))
    anonymous(app)
    client = TestClient(app)

    assert client.get("/runs/").status_code == 401
    assert client.get(f"/runs/{run.job_id}").status_code == 401


def test_pending_user_gets_403(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db, UserRole.PENDING))

    res = TestClient(app).get("/runs/")

    assert res.status_code == 403


def test_invalid_filter_q_is_422(app: FastAPI) -> None:
    res = TestClient(app).get("/runs/", params={"filter_q": "not json"})

    assert res.status_code == 422
