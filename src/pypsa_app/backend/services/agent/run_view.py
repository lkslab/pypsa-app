"""Project-scoped run view for the assistant: status, live jobs, console tail.

Reads only the DB and app-side storage, never a compute backend.
"""

import uuid

from sqlalchemy.orm import Session

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Project, Run, RunJob, RunJobStatus
from pypsa_app.backend.schemas.agent import AgentRunJob, AgentRunStatusResponse
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.failures import status_failed_jobs

RECENT_JOBS = 10
LOG_TAIL_WINDOW_BYTES = 64 * 1024


class RunNotFoundError(DomainError):
    """The run is missing or belongs to another project, indistinguishably."""

    status_code = 404

    def __init__(self) -> None:
        super().__init__("Run not found")


def get_project_run(db: Session, project: Project, run_id: uuid.UUID) -> Run:
    """The run, or a 404 when it is missing or on another project."""
    run = db.get(Run, run_id)
    if run is None or run.project_id != project.id:
        raise RunNotFoundError
    return run


def _jobs_of(run: Run, status: RunJobStatus) -> list[RunJob]:
    return [job for job in run.jobs if job.status == status]


def build_run_view(
    run: Run, *, session_id: uuid.UUID, log_lines: int
) -> AgentRunStatusResponse:
    """The run's status with its running and recent jobs and an optional log tail."""
    running = sorted(
        _jobs_of(run, RunJobStatus.RUNNING),
        key=lambda job: (job.started_at is None, job.started_at, job.snakemake_job_id),
    )
    done = [
        job
        for job in run.jobs
        if job.status in (RunJobStatus.COMPLETED, RunJobStatus.FAILED)
    ]
    done.sort(
        key=lambda job: (
            job.finished_at is not None,
            job.finished_at,
            job.snakemake_job_id,
        ),
        reverse=True,
    )
    log_tail = None
    if log_lines > 0:
        text = storage.read_console_tail(run.id, LOG_TAIL_WINDOW_BYTES)
        log_tail = "\n".join(text.splitlines()[-log_lines:])
    failed_jobs = status_failed_jobs(run)
    return AgentRunStatusResponse(
        run_id=run.id,
        status=run.status,
        configfile=run.configfile,
        exit_code=run.exit_code,
        jobs_finished=run.jobs_finished,
        total_job_count=run.total_job_count,
        completed_at=run.completed_at,
        status_reason=run.status_reason,
        error=run.error,
        failed_job=failed_jobs[0] if failed_jobs else None,
        failed_jobs=failed_jobs,
        running_jobs=[AgentRunJob.model_validate(job) for job in running],
        recent_jobs=[AgentRunJob.model_validate(job) for job in done[:RECENT_JOBS]],
        log_tail=log_tail,
        dispatched_by_session=run.agent_session_id == session_id,
    )
