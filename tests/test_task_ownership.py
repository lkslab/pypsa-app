"""A task's result is only readable by whoever queued it."""

import asyncio
import uuid
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prefect import flow
from prefect.client.orchestration import get_client
from prefect.client.schemas.objects import StateType
from prefect.states import State
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.tasks import router as tasks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    MonitorKind,
    MonitorState,
    TaskOwner,
    User,
    UserRole,
    UserStatus,
    utcnow,
)
from pypsa_app.backend.services.agent.monitors import arm_monitor
from tests.helpers.flows import new_flow_run
from tests.helpers.users import add_project

pytestmark = pytest.mark.prefect


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((tasks_router, "/tasks"))


def owned_task(db: Session, user_id: uuid.UUID) -> str:
    task_id = str(uuid.uuid4())
    db.add(TaskOwner(task_id=task_id, user_id=user_id, label="a task"))
    db.commit()
    return task_id


def owned_task_row(
    db: Session,
    user_id: uuid.UUID,
    *,
    task_id: str | None = None,
    label: str = "a task",
    created_at: datetime | None = None,
) -> TaskOwner:
    """Like ``owned_task``, but returns the row and allows backdating it."""
    owner = TaskOwner(
        task_id=task_id or str(uuid.uuid4()), user_id=user_id, label=label
    )
    db.add(owner)
    db.commit()
    if created_at is not None:
        db.execute(
            update(TaskOwner)
            .where(TaskOwner.task_id == owner.task_id)
            .values(created_at=created_at)
        )
        db.commit()
        db.refresh(owner)
    return owner


@flow(name="test-task-listing-noop")
def _noop_flow() -> None:
    """Never actually run, only its flow-run id and forced state matter."""


async def _set_state(
    flow_run_id: uuid.UUID, state_type: StateType, message: str = ""
) -> None:
    async with get_client() as client:
        await client.set_flow_run_state(
            flow_run_id, State(type=state_type, message=message), force=True
        )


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


def test_list_tasks_returns_own_rows_only(app: FastAPI, db: Session) -> None:
    caller = db.scalar(select(User).where(User.username == "system"))
    owner = owned_task_row(db, caller.id, label="my import")
    owned_task(db, add_user(db).id)

    res = TestClient(app).get("/tasks/")

    assert res.status_code == 200
    body = res.json()
    assert [item["task_id"] for item in body["data"]] == [owner.task_id]
    item = body["data"][0]
    assert item["label"] == "my import"
    assert item["state"] == "PENDING"
    assert item["monitored"] is False
    assert body["meta"]["total"] == 1
    assert body["meta"]["count"] == 1


def test_list_tasks_reads_success_state(app: FastAPI, db: Session) -> None:
    caller = db.scalar(select(User).where(User.username == "system"))
    flow_run_id = new_flow_run(_noop_flow).id
    asyncio.run(_set_state(flow_run_id, StateType.COMPLETED))
    owned_task_row(db, caller.id, task_id=str(flow_run_id))

    res = TestClient(app).get("/tasks/")

    item = res.json()["data"][0]
    assert item["state"] == "SUCCESS"
    assert item["error"] is None


def test_list_tasks_reads_failure_state_with_error(app: FastAPI, db: Session) -> None:
    caller = db.scalar(select(User).where(User.username == "system"))
    flow_run_id = new_flow_run(_noop_flow).id
    asyncio.run(_set_state(flow_run_id, StateType.FAILED, message="boom"))
    owned_task_row(db, caller.id, task_id=str(flow_run_id))

    res = TestClient(app).get("/tasks/")

    item = res.json()["data"][0]
    assert item["state"] == "FAILURE"
    assert item["error"] == "boom"


def test_list_tasks_marks_monitored_task(app: FastAPI, db: Session) -> None:
    caller = db.scalar(select(User).where(User.username == "system"))
    project = add_project(db, caller)
    session = AgentSession(user_id=caller.id, project_id=project.id)
    db.add(session)
    db.commit()
    owner = owned_task_row(db, caller.id)
    arm_monitor(
        db,
        session=session,
        kind=MonitorKind.TASK,
        subject_id=uuid.UUID(owner.task_id),
        name="task",
        message="watching",
    )

    res = TestClient(app).get("/tasks/")

    item = res.json()["data"][0]
    assert item["monitored"] is True


def test_list_tasks_drops_row_past_ownership_retention(
    app: FastAPI, db: Session
) -> None:
    caller = db.scalar(select(User).where(User.username == "system"))
    owned_task_row(db, caller.id, created_at=utcnow() - timedelta(seconds=86400 + 60))

    res = TestClient(app).get("/tasks/")

    assert res.json()["data"] == []


def test_list_tasks_drops_old_missing_flow_run(app: FastAPI, db: Session) -> None:
    """A row whose flow run Prefect no longer reports drops once it is old
    enough that it must have been vacuumed, rather than merely not yet
    materialized."""
    caller = db.scalar(select(User).where(User.username == "system"))
    owned_task_row(db, caller.id, created_at=utcnow() - timedelta(minutes=6))

    res = TestClient(app).get("/tasks/")

    assert res.json()["data"] == []


def test_list_tasks_keeps_fresh_missing_flow_run_as_pending(
    app: FastAPI, db: Session
) -> None:
    caller = db.scalar(select(User).where(User.username == "system"))
    owner = owned_task_row(db, caller.id)

    res = TestClient(app).get("/tasks/")

    item = res.json()["data"][0]
    assert item["task_id"] == owner.task_id
    assert item["state"] == "PENDING"


def test_cancel_drives_flow_run_to_cancelling(app: FastAPI, db: Session) -> None:
    caller = db.scalar(select(User).where(User.username == "system"))
    flow_run_id = new_flow_run(_noop_flow).id
    owned_task_row(db, caller.id, task_id=str(flow_run_id))

    res = TestClient(app).post(f"/tasks/{flow_run_id}/cancel")

    assert res.status_code == 200
    assert res.json()["message"] == "Task cancellation requested."

    listing = TestClient(app).get("/tasks/")
    item = listing.json()["data"][0]
    assert item["state"] == "REVOKED"


def test_cancel_clears_armed_monitor_on_the_task(app: FastAPI, db: Session) -> None:
    caller = db.scalar(select(User).where(User.username == "system"))
    flow_run_id = new_flow_run(_noop_flow).id
    owned_task_row(db, caller.id, task_id=str(flow_run_id))
    project = add_project(db, caller)
    session = AgentSession(user_id=caller.id, project_id=project.id)
    db.add(session)
    db.commit()
    monitor = arm_monitor(
        db,
        session=session,
        kind=MonitorKind.TASK,
        subject_id=flow_run_id,
        name="task",
        message="watching",
    )

    res = TestClient(app).post(f"/tasks/{flow_run_id}/cancel")

    assert res.status_code == 200
    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED


def test_cancel_by_stranger_is_404(app: FastAPI, db: Session) -> None:
    task_id = owned_task(db, add_user(db).id)
    authenticate_as(app, add_user(db))

    res = TestClient(app).post(f"/tasks/{task_id}/cancel")

    assert res.status_code == 404


def test_cancel_already_completed_task_still_answers_200(
    app: FastAPI, db: Session
) -> None:
    caller = db.scalar(select(User).where(User.username == "system"))
    flow_run_id = new_flow_run(_noop_flow).id
    asyncio.run(_set_state(flow_run_id, StateType.COMPLETED))
    owned_task_row(db, caller.id, task_id=str(flow_run_id))

    res = TestClient(app).post(f"/tasks/{flow_run_id}/cancel")

    assert res.status_code == 200
    assert res.json()["message"] == "Task cancellation requested."

    monitors = db.scalars(
        select(AgentMonitor).where(AgentMonitor.subject_id == flow_run_id)
    ).all()
    assert monitors == []
