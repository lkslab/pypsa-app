"""A task's result is only readable by whoever queued it."""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.tasks import router as tasks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import TaskOwner, User, UserRole, UserStatus

pytestmark = pytest.mark.prefect


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((tasks_router, "/tasks"))


def owned_task(db: Session, user_id: uuid.UUID) -> str:
    task_id = str(uuid.uuid4())
    db.add(TaskOwner(task_id=task_id, user_id=user_id, label="a task"))
    db.commit()
    return task_id


def add_user(
    db: Session,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=status)
    db.add(user)
    db.commit()
    return user


def authenticate_as(app: FastAPI, user: User) -> None:
    user_id = user.id

    async def _override() -> User:
        with new_session() as session:
            return session.get(User, user_id)

    app.dependency_overrides[get_current_user_optional] = _override


def test_owner_can_read_own_task(app: FastAPI, db: Session) -> None:
    caller = db.scalar(select(User).where(User.username == "system"))
    task_id = owned_task(db, caller.id)

    res = TestClient(app).get(f"/tasks/status/{task_id}")

    assert res.status_code == 200
    assert res.json()["task_id"] == task_id


def test_unknown_task_is_404(app: FastAPI) -> None:
    res = TestClient(app).get(f"/tasks/status/{uuid.uuid4()}")

    assert res.status_code == 404


def test_manage_all_permission_can_read_anyones_task(app: FastAPI, db: Session) -> None:
    # The fixture authenticates as the admin "system" user, who holds both
    # networks:manage_all and runs:manage_all.
    task_id = owned_task(db, add_user(db).id)

    res = TestClient(app).get(f"/tasks/status/{task_id}")

    assert res.status_code == 200


def test_other_users_task_is_404_not_403(app: FastAPI, db: Session) -> None:
    """404 rather than 403, so polling cannot confirm a task id exists."""
    task_id = owned_task(db, add_user(db).id)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/tasks/status/{task_id}")

    assert res.status_code == 404
