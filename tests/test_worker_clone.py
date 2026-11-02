"""The `clone` job: the project's clone facts, the job row and the entry settling it."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ErrorCode, UnprocessableError
from pypsa_app.backend.jobs import TASK_ATTEMPTS_CAP
from pypsa_app.backend.models import (
    AgentMonitor,
    Job,
    MonitorKind,
    MonitorState,
    Project,
)
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent.session_log import MemorySessionLog
from pypsa_app.backend.services.projects import workflow as workflow_module
from pypsa_app.backend.services.projects.workflow import (
    clone_project_workflow,
    workflow_status,
)
from pypsa_app.backend.workdir import git as workdir_git
from pypsa_app.backend.workdir.paths import WorkflowNotReadyError, project_dir
from pypsa_app.worker.jobs.clone import entry
from tests.helpers.agent import evaluate_monitors
from tests.helpers.agent_monitors import add_session
from tests.helpers.git import git
from tests.helpers.jobs import drain_jobs
from tests.helpers.networks import write_nc
from tests.helpers.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.project import WorkflowStatusResponse


@pytest.fixture
def db(app_factory) -> Session:
    app_factory()
    with new_session() as session:
        yield session


@pytest.fixture(autouse=True)
def _local_workflow(monkeypatch: pytest.MonkeyPatch) -> None:
    """Take a local origin path as the workflow, which selection refuses as no URL."""
    monkeypatch.setattr(
        workflow_module,
        "resolve_workflow_selection",
        lambda workflow, ref: (workflow, ref),
    )


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    repo = tmp_path / "origin"
    repo.mkdir()
    git("init", "-b", "main", cwd=repo)
    write_nc(repo / "networks" / "tiny.nc")
    git("add", "-A", cwd=repo)
    git("commit", "-m", "init", cwd=repo)
    return repo


def _clone_jobs(db: Session, project: Project) -> list[Job]:
    db.expire_all()
    return list(
        db.scalars(select(Job).where(Job.kind == "clone", Job.ref_id == project.id))
    )


async def _enqueue(
    db: Session, project: Project, origin: Path
) -> WorkflowStatusResponse:
    return await clone_project_workflow(db, editor_access(project), str(origin), "main")


async def test_enqueue_answers_cloning_and_inserts_one_open_job(
    db: Session, origin: Path
) -> None:
    project = add_project(db, add_user(db))

    resp = await _enqueue(db, project, origin)

    assert resp.status == "cloning"
    assert resp.workflow_url == str(origin)
    [job] = _clone_jobs(db, project)
    assert job.done_at is None
    assert job.group_key == f"project:{project.id}"
    assert (await workflow_status(db, project)).status == "cloning"


async def test_a_drained_clone_lands_ready_with_the_checkout_converted(
    db: Session, origin: Path
) -> None:
    project = add_project(db, add_user(db))
    await _enqueue(db, project, origin)

    assert drain_jobs(kinds=("clone",)) == 1

    db.refresh(project)
    info = await workflow_status(db, project)
    assert info.status == "ready"
    assert info.workflow_sha == git("rev-parse", "HEAD", cwd=origin)
    assert (project_dir(project) / "networks" / "tiny.record").exists()
    assert project.workflow_error is None


async def test_a_failed_clone_records_the_error_and_closes_the_job(
    db: Session, origin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, add_user(db))

    def boom(_url: str, _dest: Path, _ref: str | None = None) -> None:
        msg = "repository not found"
        raise UnprocessableError(msg)

    monkeypatch.setattr(workdir_git, "clone_repo", boom)
    await _enqueue(db, project, origin)

    drain_jobs(kinds=("clone",))

    db.refresh(project)
    assert project.workflow_error == "repository not found"
    info = await workflow_status(db, project)
    assert (info.status, info.error) == ("failed", "repository not found")
    assert all(j.done_at is not None for j in _clone_jobs(db, project))


async def test_a_second_enqueue_while_one_is_open_is_refused(
    db: Session, origin: Path
) -> None:
    project = add_project(db, add_user(db))
    await _enqueue(db, project, origin)

    with pytest.raises(WorkflowNotReadyError) as exc:
        await _enqueue(db, project, origin)

    assert exc.value.code == ErrorCode.WORKFLOW_NOT_READY


async def test_the_open_index_refuses_when_the_state_read_misses_the_row(
    db: Session, origin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, add_user(db))
    await _enqueue(db, project, origin)
    monkeypatch.setattr(
        workflow_module, "clone_state", lambda _db, _p: ("absent", None)
    )

    with pytest.raises(WorkflowNotReadyError) as exc:
        await _enqueue(db, project, origin)

    assert exc.value.code == ErrorCode.WORKFLOW_NOT_READY
    assert len(_clone_jobs(db, project)) == 1


async def test_a_retry_after_a_failure_clears_the_error_and_lands_ready(
    db: Session, origin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, add_user(db))
    real = workdir_git.clone_repo
    calls = {"n": 0}

    def flaky(url: str, dest: Path, ref: str | None = None) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            msg = "repository not found"
            raise UnprocessableError(msg)
        real(url, dest, ref)

    monkeypatch.setattr(workdir_git, "clone_repo", flaky)
    await _enqueue(db, project, origin)
    drain_jobs(kinds=("clone",))
    db.refresh(project)
    assert project.workflow_error == "repository not found"

    await _enqueue(db, project, origin)
    db.refresh(project)
    assert project.workflow_error is None
    drain_jobs(kinds=("clone",))

    db.refresh(project)
    assert (await workflow_status(db, project)).status == "ready"
    assert project.workflow_error is None


def test_entry_on_a_deleted_project_marks_the_job_done(db: Session) -> None:
    project_id = add_project(db, add_user(db)).id
    jobs.enqueue(db, "clone", project_id, group_key=f"project:{project_id}")
    db.commit()
    project = db.get(Project, project_id)
    db.delete(project)
    db.commit()

    assert entry(project_id) == 0

    [job] = db.scalars(select(Job).where(Job.ref_id == project_id)).all()
    db.refresh(job)
    assert job.done_at is not None


async def test_entry_past_the_attempts_cap_gives_up(
    db: Session, origin: Path, caplog: pytest.LogCaptureFixture
) -> None:
    project = add_project(db, add_user(db))
    await _enqueue(db, project, origin)
    [job] = _clone_jobs(db, project)
    job.attempts = TASK_ATTEMPTS_CAP + 1
    db.commit()

    with caplog.at_level(logging.WARNING):
        assert entry(project.id) == 0

    db.refresh(project)
    assert project.workflow_error == f"gave up after {TASK_ATTEMPTS_CAP + 1} attempts"
    assert any("Clone gave up" in r.getMessage() for r in caplog.records)
    assert all(j.done_at is not None for j in _clone_jobs(db, project))


async def test_an_unexpected_error_reads_generically_and_settles(
    db: Session, origin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, add_user(db))
    await _enqueue(db, project, origin)

    def boom(_project_id: object) -> str:
        msg = "secret path /x"
        raise RuntimeError(msg)

    monkeypatch.setattr("pypsa_app.worker.jobs.clone.clone_workflow", boom)

    assert entry(project.id) == 0

    db.refresh(project)
    assert project.workflow_error == "An unexpected error occurred"
    assert all(j.done_at is not None for j in _clone_jobs(db, project))


def test_clone_workflow_without_a_url_is_refused(db: Session) -> None:
    project_id = add_project(db, add_user(db)).id

    with pytest.raises(ValueError, match="has no workflow url to clone"):
        workflow_module.clone_workflow(project_id)


@pytest.mark.parametrize("outcome", ["ready", "failed"])
async def test_the_clone_monitor_fires_on_both_outcomes(
    db: Session,
    origin: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    if outcome == "failed":

        def boom(_url: str, _dest: Path, _ref: str | None = None) -> None:
            msg = "repository not found"
            raise UnprocessableError(msg)

        monkeypatch.setattr(workdir_git, "clone_repo", boom)
    await _enqueue(db, project, origin)
    monitor = monitors_module.arm_monitor(
        db,
        session=add_session(db, user, project),
        kind=MonitorKind.CLONE,
        subject_id=project.id,
        name=monitors_module.WORKFLOW_CLONE_NAME,
        message="watching",
    )
    drain_jobs(kinds=("clone",))

    await evaluate_monitors(MemorySessionLog())

    db.expire_all()
    fired = db.get(AgentMonitor, monitor.id)
    assert fired is not None
    assert fired.state == MonitorState.FIRED
    assert fired.outcome is not None
    assert fired.outcome["state"] == outcome
