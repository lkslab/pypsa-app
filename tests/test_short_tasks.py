"""``execute_task`` over a real workdir: result envelope, errors, job close."""

import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, Task, TaskStatus
from pypsa_app.backend.services.tasks import queue
from pypsa_app.backend.tasks import short_tasks
from pypsa_app.backend.tasks.task_job import execute_task
from tests.helpers.git import git
from tests.helpers.jobs import drain_jobs
from tests.helpers.users import admin_user


@pytest.fixture
def db(app_factory) -> Session:
    app_factory()
    with new_session() as session:
        yield session


def _origin(tmp_path: Path) -> Path:
    repo = tmp_path / "origin"
    repo.mkdir()
    git("init", "-b", "main", cwd=repo)
    (repo / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    git("add", "-A", cwd=repo)
    git("commit", "-m", "init", cwd=repo)
    return repo


def _queue_clone(db: Session, url: str) -> Task:
    project = Project(name="p")
    db.add(project)
    db.commit()
    return queue.enqueue_task(
        db,
        kind="clone",
        project=project,
        owner=admin_user(db),
        label="Workflow clone",
        payload={"project_id": str(project.id), "url": url, "ref": "main"},
    )


def _fresh(db: Session, task: Task) -> Task:
    db.expire_all()
    return db.get(Task, task.id)


def test_a_clone_runs_to_succeeded_with_the_sha_and_closes_the_job(
    db: Session, tmp_path: Path
) -> None:
    repo = _origin(tmp_path)
    task = _queue_clone(db, str(repo))

    status = execute_task(task.id)

    task = _fresh(db, task)
    assert status is TaskStatus.SUCCEEDED
    assert task.status is TaskStatus.SUCCEEDED
    assert task.result["status"] == "success"
    assert task.result["task_id"] == str(task.id)
    assert task.result["data"] == git("rev-parse", "HEAD", cwd=repo)
    assert task.result["request"] == task.payload
    assert task.started_at is not None
    assert task.finished_at is not None
    assert task.error is None
    assert jobs.open_job(db, "task", task.id) is None


def test_a_git_failure_is_a_failed_task_with_a_sanitized_error(
    db: Session, tmp_path: Path
) -> None:
    task = _queue_clone(db, str(tmp_path / "no-such-repo"))

    status = execute_task(task.id)

    task = _fresh(db, task)
    assert status is TaskStatus.FAILED
    assert task.status is TaskStatus.FAILED
    assert task.result is None
    assert "does not appear to be a git repository" in task.error
    assert task.finished_at is not None
    assert jobs.open_job(db, "task", task.id) is None


def test_an_os_error_is_sanitized_before_it_is_stored(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: Any) -> str:
        raise OSError("/etc/shadow")

    monkeypatch.setattr(short_tasks, "clone_workflow", boom)
    task = _queue_clone(db, "https://example.com/wf.git")

    execute_task(task.id)

    assert _fresh(db, task).error == "A file system error occurred"


def test_a_result_that_cannot_be_serialised_settles_failed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(short_tasks, "clone_workflow", lambda *_a: object())
    task = _queue_clone(db, "https://example.com/wf.git")

    assert execute_task(task.id) is TaskStatus.FAILED

    task = _fresh(db, task)
    assert task.status is TaskStatus.FAILED
    assert task.error == "Task result could not be serialised"
    assert task.finished_at is not None
    assert jobs.open_job(db, "task", task.id) is None


def test_the_clone_body_hands_the_service_a_uuid(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[Any, ...]] = []

    def fake_clone(*args: Any) -> str:
        seen.append(args)
        return "abc1234"

    monkeypatch.setattr(short_tasks, "clone_workflow", fake_clone)
    task = _queue_clone(db, "https://example.com/wf.git")

    execute_task(task.id)

    assert seen == [
        (uuid.UUID(task.payload["project_id"]), "https://example.com/wf.git", "main")
    ]
    assert _fresh(db, task).result["data"] == "abc1234"


def test_a_running_row_is_run_again(db: Session, monkeypatch: pytest.MonkeyPatch):
    """A re-claimed job finds its row RUNNING and runs it, bodies being idempotent."""
    monkeypatch.setattr(short_tasks, "clone_workflow", lambda *_a: "sha")
    task = _queue_clone(db, "u")
    task.status = TaskStatus.RUNNING
    db.commit()

    assert execute_task(task.id) is TaskStatus.SUCCEEDED


def test_a_settled_task_is_not_run_again(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: Any) -> str:
        raise AssertionError("body must not run")

    monkeypatch.setattr(short_tasks, "clone_workflow", boom)
    task = _queue_clone(db, "u")
    queue.settle_cancelled(db, task.id)
    db.commit()
    task_id = task.id
    # A redelivered job for the settled task.
    jobs.enqueue(db, "task", task_id, group_key=None)
    db.commit()

    assert execute_task(task_id) is TaskStatus.CANCELLED
    assert jobs.open_job(db, "task", task_id) is None


def test_a_cancel_that_lands_while_the_body_runs_is_kept(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _queue_clone(db, "u")

    def body(*_args: Any) -> str:
        with new_session() as other:
            queue.settle_cancelled(other, task.id)
            other.commit()
        return "sha"

    monkeypatch.setattr(short_tasks, "clone_workflow", body)

    assert execute_task(task.id) is TaskStatus.CANCELLED
    assert _fresh(db, task).status is TaskStatus.CANCELLED


def test_a_job_whose_task_is_gone_is_closed(db: Session) -> None:
    missing = uuid.uuid4()
    jobs.enqueue(db, "task", missing, group_key=None)
    db.commit()

    execute_task(missing)

    assert jobs.open_job(db, "task", missing) is None


def test_drain_jobs_executes_every_queued_task(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(short_tasks, "clone_workflow", lambda *_a: "sha")
    tasks = [_queue_clone(db, "u"), _queue_clone(db, "u")]

    assert drain_jobs() == 2

    assert [_fresh(db, t).status for t in tasks] == [TaskStatus.SUCCEEDED] * 2
    assert drain_jobs() == 0


def test_every_task_kind_has_a_body() -> None:
    assert set(short_tasks.TASK_BODIES) == {
        "clone",
        "upload",
        "upload_url",
        "convert",
        "annotate",
        "seed_figures",
        "seed_comparisons",
        "sync_datasets",
    }
