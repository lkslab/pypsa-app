"""Project-scoped run view for the assistant: status, live jobs, console tail.

Reads only the DB and app-side storage, never a compute backend.
"""

import uuid

from sqlalchemy.orm import Session

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Project, Run, RunJobStatus
from pypsa_app.backend.services.agent.results import AgentRunJob, AgentRunStatusResponse
from pypsa_app.backend.services.runs import logs, storage
from pypsa_app.backend.services.runs.failures import status_failed_jobs

RECENT_JOBS = 10
LOG_TAIL_WINDOW_BYTES = 64 * 1024
JOB_LOG_LINES = 200


MAX_ANCESTOR_STEPS = 32


def get_project_run(
    db: Session, project: Project, run_id: uuid.UUID, *, ancestors: bool = False
) -> Run:
    """The run, or a 404 when it is missing or on another project.

    With ``ancestors`` a run of any project the given one was forked from counts
    too, so a branch reads the runs it references.
    """
    run = db.get(Run, run_id)
    if run is not None and _on_project_or_ancestor(
        db, project, run, ancestors=ancestors
    ):
        return run
    msg = "Run not found"
    raise NotFoundError(msg)


def _on_project_or_ancestor(
    db: Session, project: Project, run: Run, *, ancestors: bool
) -> bool:
    if run.project_id == project.id:
        return True
    seen = {project.id}
    current = project
    for _ in range(MAX_ANCESTOR_STEPS if ancestors else 0):
        parent_id = current.forked_from_id
        if parent_id is None or parent_id in seen:
            return False
        if run.project_id == parent_id:
            return True
        seen.add(parent_id)
        parent = db.get(Project, parent_id)
        if parent is None:
            return False
        current = parent
    return False


def build_run_view(
    run: Run, *, session_id: uuid.UUID, log_lines: int, job: int | None = None
) -> AgentRunStatusResponse:
    """The run's status, its running and recent jobs, a log tail or job log."""
    running = sorted(
        [job for job in run.jobs if job.status == RunJobStatus.RUNNING],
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
    job_log = None
    if job is not None:
        tagged = logs.console_lines(run.id, job=job, tail=JOB_LOG_LINES)
        job_log = "\n".join(line.text for line in tagged)
    failed_jobs = status_failed_jobs(run)
    return AgentRunStatusResponse(
        run_id=run.id,
        status=run.status,
        cancelling=run.cancelling,
        configfile=run.configfile,
        exit_code=run.exit_code,
        jobs_finished=run.jobs_finished,
        total_job_count=run.total_job_count,
        completed_at=run.completed_at,
        status_reason=run.status_reason,
        telemetry_missing=run.telemetry_missing,
        error=run.error,
        failed_job=failed_jobs[0] if failed_jobs else None,
        failed_jobs=failed_jobs,
        running_jobs=[AgentRunJob.model_validate(job) for job in running],
        recent_jobs=[AgentRunJob.model_validate(job) for job in done[:RECENT_JOBS]],
        log_tail=log_tail,
        job_log=job_log,
        dispatched_by_session=run.agent_session_id == session_id,
    )
