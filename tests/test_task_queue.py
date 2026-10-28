"""Short tasks as rows: queueing, status mapping, listing and cancel."""

import uuid
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend import jobs
from pypsa_app.backend.api.routes.tasks import router as tasks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import claim_job
from pypsa_app.backend.models import (
    AgentSession,
    Job,
    MonitorKind,
    MonitorState,
    Task,
    TaskStatus,
    User,
    utcnow,
)
from pypsa_app.backend.services.agent.monitors import arm_monitor
from pypsa_app.backend.services.tasks import queue
from tests.helpers.users import add_project, admin_user


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((tasks_router, "/tasks"))


def _task(
    db: Session,
    user: User | None,
    *,
    status: TaskStatus = TaskStatus.QUEUED,
    label: str = "a task",
    open_job: bool = True,
    kind: str = "upload",
    **fields,
) -> Task:
    task = Task(
        id=uuid.uuid4(),
        kind=kind,
        status=status,
        user_id=user.id if user else None,
        label=label,
        payload={},
        **fields,
    )
    db.add(task)
    if open_job:
        jobs.enqueue(db, "task", task.id, group_key=None)
    db.commit()
    return task


def _arm(db: Session, user: User, task: Task):
    project = add_project(db, user)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return arm_monitor(
        db,
        session=session,
        kind=MonitorKind.TASK,
        subject_id=task.id,
        name="task",
        message="watching",
    )


# --- queueing ---------------------------------------------------------------


async def test_queue_task_inserts_a_row_and_an_open_job(app: FastAPI, db: Session):
    owner = admin_user(db)
    project = add_project(db, owner)
    payload = {"project_id": str(project.id), "upload_id": uuid.uuid4().hex}

    queued = await queue.queue_task(
        db,
        kind="upload",
        owner=owner,
        project=project,
        label="Upload network",
        payload=payload,
    )

    task = db.get(Task, uuid.UUID(queued.task_id))
    assert task.status is TaskStatus.QUEUED
    assert task.kind == "upload"
    assert task.user_id == owner.id
    assert task.project_id == project.id
    assert task.label == "Upload network"
    assert task.payload == payload
    job = jobs.open_job(db, "task", task.id)
    assert job is not None
    assert job.group_key is None
    assert queued.status_url.endswith(f"/tasks/status/{queued.task_id}")


async def test_queue_task_passes_its_group_key_to_the_job(app: FastAPI, db: Session):
    owner = admin_user(db)
    project = add_project(db, owner)

    queued = await queue.queue_task(
        db,
        kind="clone",
        owner=owner,
        project=project,
        label="Workflow clone",
        payload={},
        group_key=f"project:{project.id}",
    )

    job = jobs.open_job(db, "task", uuid.UUID(queued.task_id))
    assert job is not None
    assert job.group_key == f"project:{project.id}"


async def test_queue_task_prunes_nothing(app: FastAPI, db: Session):
    owner = admin_user(db)
    project = add_project(db, owner)
    old = _task(db, owner, status=TaskStatus.SUCCEEDED, open_job=False)
    old.finished_at = utcnow() - timedelta(days=5)
    db.commit()

    await queue.queue_task(
        db, kind="clone", owner=owner, project=project, label="x", payload={}
    )

    assert db.get(Task, old.id) is not None


async def test_queue_task_truncates_an_overlong_label(app: FastAPI, db: Session):
    owner = admin_user(db)
    project = add_project(db, owner)

    queued = await queue.queue_task(
        db, kind="clone", owner=owner, project=project, label="x" * 300, payload={}
    )

    assert len(db.get(Task, uuid.UUID(queued.task_id)).label) == 255


def test_a_repeated_idempotency_key_returns_the_first_row(app: FastAPI, db: Session):
    project = add_project(db, admin_user(db))
    kwargs = {
        "kind": "convert",
        "project": project,
        "payload": {},
        "label": "c",
        "idempotency_key": "k",
    }

    first = queue.enqueue_task(db, **kwargs)
    first.status = TaskStatus.FAILED
    db.commit()
    again = queue.enqueue_task(db, **kwargs)

    assert again.id == first.id
    assert again.status is TaskStatus.FAILED
    assert len(db.scalars(select(Task)).all()) == 1
    assert len(db.scalars(select(Job)).all()) == 1


# --- status mapping ---------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "state"),
    [
        (TaskStatus.QUEUED, "PENDING"),
        (TaskStatus.RUNNING, "PROGRESS"),
        (TaskStatus.SUCCEEDED, "SUCCESS"),
        (TaskStatus.FAILED, "FAILURE"),
        (TaskStatus.CANCELLED, "REVOKED"),
    ],
)
def test_every_task_status_maps_to_a_public_state(
    app: FastAPI, db: Session, status: TaskStatus, state: str
):
    task = _task(db, admin_user(db), status=status)

    assert queue.task_status(task).state == state


def test_success_carries_the_stored_result(app: FastAPI, db: Session):
    result = {"status": "success", "data": {"answer": 42}}
    task = _task(db, admin_user(db), status=TaskStatus.SUCCEEDED, result=result)

    response = queue.get_task_status(db, task.id)

    assert response.state == "SUCCESS"
    assert response.result == result


def test_failure_carries_the_error_and_cancel_reads_revoked(app: FastAPI, db: Session):
    user = admin_user(db)
    failed = _task(db, user, status=TaskStatus.FAILED, error="it broke")
    cancelled = _task(db, user, status=TaskStatus.CANCELLED)

    assert queue.task_status(failed).error == "it broke"
    assert queue.task_status(cancelled).error == "Task was cancelled"


def test_status_route_polls_a_queued_task(app: FastAPI, db: Session):
    task = _task(db, admin_user(db))

    res = TestClient(app).get(f"/tasks/status/{task.id}")

    assert res.status_code == 200
    assert res.json()["state"] == "PENDING"


# --- listing ----------------------------------------------------------------


def test_list_shows_own_rows_newest_first(app: FastAPI, db: Session):
    caller = admin_user(db)
    other = User(username="other")
    db.add(other)
    db.commit()
    older = _task(db, caller, label="older")
    newer = _task(db, caller, label="newer")
    older.created_at = utcnow() - timedelta(minutes=5)
    _task(db, other, label="not mine")
    db.commit()

    body = TestClient(app).get("/tasks/").json()

    assert [item["task_id"] for item in body["data"]] == [str(newer.id), str(older.id)]
    assert body["data"][0]["state"] == "PENDING"
    assert body["data"][0]["monitored"] is False
    assert body["meta"]["total"] == 2


def test_list_carries_the_failure_error(app: FastAPI, db: Session):
    _task(db, admin_user(db), status=TaskStatus.FAILED, error="boom")

    item = TestClient(app).get("/tasks/").json()["data"][0]

    assert item["state"] == "FAILURE"
    assert item["error"] == "boom"


def test_list_flags_a_monitored_task(app: FastAPI, db: Session):
    caller = admin_user(db)
    task = _task(db, caller)
    _arm(db, caller, task)

    assert TestClient(app).get("/tasks/").json()["data"][0]["monitored"] is True


def test_list_drops_rows_past_the_retention(app: FastAPI, db: Session):
    task = _task(db, admin_user(db))
    task.created_at = utcnow() - jobs.JOB_RETENTION - timedelta(seconds=60)
    db.commit()

    assert TestClient(app).get("/tasks/").json()["data"] == []


# --- cancel -----------------------------------------------------------------


def test_cancel_of_an_unclaimed_task_settles_it_and_leaves_the_monitor_armed(
    app: FastAPI, db: Session
):
    caller = admin_user(db)
    task = _task(db, caller)
    monitor = _arm(db, caller, task)

    res = TestClient(app).post(f"/tasks/{task.id}/cancel")

    assert res.status_code == 200
    assert res.json()["message"] == "Task cancellation requested."
    db.expire_all()
    assert task.status is TaskStatus.CANCELLED
    assert task.finished_at is not None
    assert jobs.open_job(db, "task", task.id) is None
    assert monitor.state == MonitorState.ARMED


def test_cancel_of_a_held_task_only_sets_the_flag(app: FastAPI, db: Session):
    caller = admin_user(db)
    task = _task(db, caller, status=TaskStatus.RUNNING)
    monitor = _arm(db, caller, task)
    db.commit()
    with new_session() as claimer:
        assert claim_job(claimer, kinds=("task",), claimed_by=uuid.uuid4()) is not None

    res = TestClient(app).post(f"/tasks/{task.id}/cancel")

    assert res.status_code == 200
    db.expire_all()
    assert task.status is TaskStatus.RUNNING
    job = jobs.open_job(db, "task", task.id)
    assert job is not None
    assert job.cancel_requested is True
    assert monitor.state == MonitorState.ARMED


def test_cancel_of_a_finished_task_changes_nothing(app: FastAPI, db: Session):
    task = _task(db, admin_user(db), status=TaskStatus.SUCCEEDED, open_job=False)

    res = TestClient(app).post(f"/tasks/{task.id}/cancel")

    assert res.status_code == 200
    db.expire_all()
    assert task.status is TaskStatus.SUCCEEDED


def test_settle_cancelled_skips_a_terminal_task(app: FastAPI, db: Session):
    task = _task(db, admin_user(db), status=TaskStatus.FAILED)

    assert queue.settle_cancelled(db, task.id) is False
    db.commit()
    assert task.status is TaskStatus.FAILED


def test_latest_task_and_tasks_by_ids(app: FastAPI, db: Session):
    user = admin_user(db)
    project = add_project(db, user)
    first = _task(db, user, project_id=project.id, kind="clone")
    first.created_at = utcnow() - timedelta(minutes=1)
    second = _task(db, user, project_id=project.id, kind="clone")
    db.commit()

    assert queue.latest_task(db, kind="clone", project_id=project.id).id == second.id
    assert queue.latest_task(db, kind="upload", project_id=project.id) is None
    found = queue.tasks_by_ids(db, [first.id, uuid.uuid4()])
    assert set(found) == {first.id}
    assert queue.tasks_by_ids(db, []) == {}
