"""A task's status and cancel are only available to whoever queued it, or an admin."""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.tasks import router as tasks_router
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Task, TaskStatus, User
from pypsa_app.backend.services.tasks.queue import (
    require_task_access,
)
from tests.helpers.users import add_user, admin_user, authenticate_as


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((tasks_router, "/tasks"))


def owned_task(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    task = Task(
        kind="upload", status=TaskStatus.QUEUED, user_id=user_id, label="a task"
    )
    db.add(task)
    db.commit()
    return task.id


def test_owner_can_read_own_task(app: FastAPI, db: Session) -> None:
    task_id = owned_task(db, admin_user(db).id)

    res = TestClient(app).get(f"/tasks/status/{task_id}")

    assert res.status_code == 200
    assert res.json()["task_id"] == str(task_id)


def test_unknown_task_is_404(app: FastAPI) -> None:
    res = TestClient(app).get(f"/tasks/status/{uuid.uuid4()}")

    assert res.status_code == 404


def test_an_admin_can_read_anyones_task(app: FastAPI, db: Session) -> None:
    # The fixture authenticates as the admin "system" user.
    task_id = owned_task(db, add_user(db).id)

    res = TestClient(app).get(f"/tasks/status/{task_id}")

    assert res.status_code == 200


def test_other_users_task_is_404_not_403(app: FastAPI, db: Session) -> None:
    """404 rather than 403, so polling cannot confirm a task id exists."""
    task_id = owned_task(db, add_user(db).id)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/tasks/status/{task_id}")

    assert res.status_code == 404


def test_cancel_by_a_stranger_is_404_and_leaves_the_task(
    app: FastAPI, db: Session
) -> None:
    task_id = owned_task(db, add_user(db).id)
    authenticate_as(app, add_user(db))

    res = TestClient(app).post(f"/tasks/{task_id}/cancel")

    assert res.status_code == 404
    db.expire_all()
    assert db.get(Task, task_id).status is TaskStatus.QUEUED


def test_require_task_access_returns_the_row_to_its_owner(db: Session, app: FastAPI):
    owner: User = add_user(db)
    task_id = owned_task(db, owner.id)

    assert require_task_access(db, task_id, owner).id == task_id
    with pytest.raises(NotFoundError):
        require_task_access(db, task_id, add_user(db))
