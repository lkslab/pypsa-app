"""Run response schemas"""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from pypsa_app.backend.models import (
    ProjectRole,
    RunJobCache,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
)
from pypsa_app.backend.schemas.backend import BackendPublicResponse
from pypsa_app.backend.schemas.common import ListMeta
from pypsa_app.backend.schemas.cost import CostBlock


class RunCreate(BaseModel):
    """POST /runs request body."""

    project_id: uuid.UUID = Field(
        ...,
        description="Project the run belongs to and executes inside.",
    )
    configfile: str | None = Field(
        default=None,
        description="Path to a Snakemake config file in the workflow repo.",
    )
    snakemake_args: list[str] | None = Field(
        default=None,
        description=(
            "Additional snakemake arguments appended to the backend's execution "
            "defaults. No need to pass own execution defaults like `--cores` or "
            "`--profile`."
        ),
    )
    backend_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "Compute backend that executes this run. "
            "Required when more than one backend is active."
        ),
    )
    pull: list[str] | None = Field(
        default=None,
        description=(
            "rsync filter patterns, workdir-relative, selecting what a backend "
            "that pulls outputs back to the hub brings back. None pulls "
            "everything the backend allows."
        ),
    )
    callback_url: HttpUrl | None = Field(
        default=None,
        description=(
            "Webhook invoked when the run finishes. "
            "Host must match the allowed callback domains setting."
        ),
    )


class RunSummary(BaseModel):
    """Lightweight run representation for list endpoints."""

    id: uuid.UUID
    status: RunStatus
    # Set when the run executes a study's bundle.
    study_id: uuid.UUID | None = None
    project_id: uuid.UUID
    # The caller's role on the run's project, stamped by the route/service
    # that resolved it rather than recomputed from a raw project_id.
    effective_role: ProjectRole
    # The ledger's compute and exec spend on the run.
    cost: CostBlock
    # Set when an agent turn created the run, so the run links back to its chat.
    agent_session_id: uuid.UUID | None = None
    backend: BackendPublicResponse
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    workflow: str
    configfile: str | None = None
    git_sha: str | None = None
    git_dirty: bool | None = None
    total_job_count: int | None = None
    jobs_finished: int | None = None
    exit_code: int | None = None
    # Set only when a forced terminal fires, null for a run that ended
    # through its own natural report.
    status_reason: str | None = None
    # True when a job-reported terminal run emitted no events, null until decided.
    telemetry_missing: bool | None = None
    # Whether a config snapshot was captured. The content is served separately.
    has_config_snapshot: bool = False
    # A cancel was requested and the worker has not settled the run yet.
    cancelling: bool = False
    # Whether the run's changes are in the project snapshot, null for a run that never
    # touched the workdir.
    published: bool | None = None
    # Cancelled because the wallet ran out, so clients need not match prose.
    cancelled_for_budget: bool = False
    # Whether the requesting user has an ARMED monitor on this run, stamped
    # by the route/service that resolved it, never read off the ORM row.
    monitored: bool = False


class ConsoleLine(BaseModel):
    """One console line with the Snakemake job it belongs to, if any.

    ``n`` counts from 1 per console; ``error`` marks every line of an
    ``Error in rule`` block.
    """

    n: int
    text: str
    job: int | None
    error: bool


class RunJobFailure(BaseModel):
    """Summary of a run's earliest failed job, surfaced on ``RunResponse``.

    ``from_attributes`` so it validates straight off a ``RunJob`` ORM row
    (``record.earliest_failed_job``'s return type), field-for-field the same names as
    ``RunJobResponse``.
    """

    model_config = ConfigDict(from_attributes=True)

    snakemake_job_id: int
    rule: str
    wildcards: dict[str, Any] | None = None
    error_message: str | None = None
    traceback: str | None = None
    log_path: str | None = None
    scheduler_job_id: str | None = None
    cause_class: RunJobCauseClass | None = None
    cause: str | None = None


class JobEdge(BaseModel):
    """An input edge: the producing job and the file that joins them."""

    job: int
    path: str


class RunJobResponse(BaseModel):
    """One ``run_jobs`` row, everything but its own and its run's id."""

    model_config = ConfigDict(from_attributes=True)

    snakemake_job_id: int
    rule: str
    wildcards: dict[str, Any] | None = None
    resources: dict[str, Any] | None = None
    threads: int | None = None
    status: RunJobStatus
    started_at: datetime | None = None
    finished_at: datetime | None = None
    shellcmd: str | None = None
    log_path: str | None = None
    benchmark_path: str | None = None
    error_message: str | None = None
    traceback: str | None = None
    wall_seconds: float | None = None
    max_rss_mb: float | None = None
    cpu_seconds: float | None = None
    io_in_mb: float | None = None
    io_out_mb: float | None = None
    cache: RunJobCache | None = None
    reason: str | None = None
    scheduler_job_id: str | None = None
    cause_class: RunJobCauseClass | None = None
    cause: str | None = None
    upstream: list[int] = Field(default_factory=list)
    inputs: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    upstream_edges: list[JobEdge] = Field(default_factory=list)

    @field_validator("inputs", "outputs", mode="before")
    @classmethod
    def _null_row_list_is_empty(cls, value: Any) -> Any:
        return [] if value is None else value


class RuleAggregate(BaseModel):
    """Per-rule roll-up of a run's job rows."""

    rule: str
    jobs: int
    completed: int
    failed: int
    wall_max_seconds: float | None = None
    wall_total_seconds: float | None = None
    peak_rss_mb: float | None = None
    cpu_seconds: float | None = None
    mem_mb_requested_max: float | None = None
    cached: int


class RunJobsResponse(BaseModel):
    """``GET /runs/{run_id}/jobs`` payload: rows, per-rule aggregates, DAG."""

    jobs: list[RunJobResponse]
    rules: list[RuleAggregate]
    rulegraph: Any | None = None


class RunWork(BaseModel):
    """What a run did, derived from its job rows."""

    # The run succeeded without any job to execute.
    up_to_date: bool
    # Completed jobs that were not served from the cache.
    jobs_computed: int
    cache_hits: int


class RunResponse(RunSummary):
    """Full run detail returned by the API."""

    # Summed compute and exec core-seconds from the ledger, null without usage rows.
    core_seconds: float | None = None
    snakemake_args: list[str] | None = None
    pull: list[str] | None = None
    keep: list[str] = []
    callback_url: str | None = None
    # The workflow-level failure message, null unless the run's `error` event fired.
    error: str | None = None
    # The run's earliest failed job, null for a run with no FAILED job row.
    failed_job: RunJobFailure | None = None
    # Workdir-relative paths a collect found already newer at the hub and left
    # alone. Null until a collect has run, empty once one has and skipped none.
    skipped_paths: list[str] | None = None
    work: RunWork


class ConfigDeviation(BaseModel):
    """One config leaf whose effective value differs from the workflow default."""

    path: str
    default: Any | None = None
    current: Any | None = None


class ConfigDeviationsResponse(BaseModel):
    """Semantic config diff. Knobs the run or the live checkout changes vs defaults."""

    base_sha: str
    configfile: str
    default_config_path: str
    deviations: list[ConfigDeviation]


class RunListMeta(ListMeta):
    """Extended pagination meta with run-specific filter options."""

    statuses: list[str] | None = None
    workflows: list[str] | None = None
    configfiles: list[str] | None = None
    backends: list[BackendPublicResponse] | None = None


class RunListResponse(BaseModel):
    data: list[RunSummary]
    meta: RunListMeta
