"""Shared builders and fake backends for the run job tests."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker.jobs.run import execute_run
from tests.support.fakes.compute import (
    FakeComputeBackend,
)
from tests.support.git import mark_checkout
from tests.support.timing import fast_timing
from tests.support.users import editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.worker.timing import Timing
    from runner.models import JobStatusResponse

WORKFLOW_URL = "https://example.invalid/workflow.git"


def _project(db: Session, **kwargs: object) -> Project:
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}", **kwargs)
    db.add(project)
    db.commit()
    return project


def _make_clone_dir(project: Project) -> None:
    """A `.git` marker, all `prepare` checks for; no real git repo needed."""
    mark_checkout(project_dir(project))


def _backend(db: Session) -> ComputeBackendRow:
    backend = ComputeBackendRow(
        name=f"b-{uuid.uuid4().hex[:6]}",
        type=BackendType.SLURM_SSH,
        is_active=True,
    )
    db.add(backend)
    db.commit()
    return backend


def _queued_run(
    db: Session, project: Project, backend: ComputeBackendRow, **kwargs: object
) -> Run:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        backend_id=backend.id,
        workflow=kwargs.pop("workflow", WORKFLOW_URL),
        status=RunStatus.QUEUED,
        **kwargs,
    )
    db.add(run)
    jobs.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    return run


async def _execute(run: Run, timing: Timing | None = None):
    return await execute_run(run.id, adoption=False, timing=timing or fast_timing())


class _RouteCancelsAfterFirstTick(FakeComputeBackend):
    """Simulates the cancel route settling the row between two monitor ticks."""

    def __init__(
        self, statuses: list[JobStatusResponse | Exception], run_id: uuid.UUID
    ) -> None:
        super().__init__(statuses)
        self._run_id = run_id
        self._cancelled_row = False

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        result = await super().status(job_id, workdir)
        if not self._cancelled_row:
            with new_session() as db:
                run = db.get(Run, self._run_id)
                run.status = RunStatus.CANCELLED
                run.status_reason = "cancelled by route"
                run.completed_at = utcnow()
                db.commit()
            self._cancelled_row = True
        return result


class _CancelsThenReports(FakeComputeBackend):
    """Settles the row through the cancel service on the first `status` call."""

    def __init__(
        self,
        statuses: list[JobStatusResponse | Exception],
        run_id: uuid.UUID,
        callbacks: list,
    ) -> None:
        super().__init__(statuses)
        self._run_id = run_id
        self._callbacks = callbacks
        self._done = False

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        if not self._done:
            self._done = True
            with new_session() as other:
                run = other.get(Run, self._run_id)
                outcome = control.cancel_run(other, editor_access(run.project), run)
            self._callbacks.append(outcome.callback)
        return await super().status(job_id, workdir)


def _row_at_collect(run_id: uuid.UUID, seen: list[dict[str, object]]) -> None:
    """Snapshot the row (status, completed_at, open job) as `collect` sees it."""
    with new_session() as peek:
        row = peek.get(Run, run_id)
        seen.append(
            {
                "status": row.status,
                "completed_at": row.completed_at,
                "job_open": jobs.open_job(peek, "run", run_id) is not None,
            }
        )


def _running_run(
    db: Session, project: Project, backend: ComputeBackendRow, **kwargs: object
) -> Run:
    """A RUNNING row with its job open, as a dead worker leaves one."""
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        backend_id=backend.id,
        workflow=kwargs.pop("workflow", WORKFLOW_URL),
        status=RunStatus.RUNNING,
        **kwargs,
    )
    db.add(run)
    jobs.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    return run


async def _adopt(run: Run):
    return await execute_run(run.id, adoption=True, timing=fast_timing())
