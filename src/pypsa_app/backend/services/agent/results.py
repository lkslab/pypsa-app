"""Result shapes the agent's session actions and tools return."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field

from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.referee.verdict import Finding
from pypsa_app.backend.schemas.run import RunJobFailure
from pypsa_app.backend.schemas.statistics import (
    MAX_AGENT_STATISTICS_NETWORKS,
    MAX_BATCH_SPECS,
)
from pypsa_app.backend.utils.allowlists import StatisticName
from pypsa_app.backend.utils.refs import network_ref, report_ref, run_ref


class AgentReportResponse(BaseModel):
    """The session's bound report, ``updated_at`` being the ``save_report`` token."""

    report_id: UUID
    name: str
    markdown: str
    updated_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return report_ref(self.report_id)


class AgentReportSaved(BaseModel):
    """A save's receipt, holding the report and the token for the next save."""

    report_id: UUID
    name: str
    updated_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return report_ref(self.report_id)


class AgentRunCreatedResponse(BaseModel):
    run_id: UUID
    # RunStatus serializes to its value since it is a StrEnum.
    status: str
    name: str
    monitor_id: UUID

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return run_ref(self.run_id)


class AgentSharedResources(BaseModel):
    """The harness's `run.shared_resources` for a submission, with the
    sentence that explains it."""

    policy: Literal["base", False]
    exclude: list[str] = Field(default_factory=list)
    reason: str = ""
    # The scenario keys that forced per-scenario resources; empty when shared.
    unshared_keys: list[str] = Field(default_factory=list)


class AgentStagedFile(BaseModel):
    """One file a submission stages in its own directory: a method payload's
    rule or script, or the bundle's own code, rule or data change."""

    # Relative to the submission's staging directory.
    path: str
    # What the file is for (rule, script, data, ...).
    role: str
    # "methods/<id>/payload" or the bundle address of the change.
    origin: str


class AgentRunScenario(BaseModel):
    """One scenario of a bundle run's submission."""

    name: str
    # Workdir-relative, the network that exists on disk right now; null
    # until the scenario's compose or solve step has produced one.
    network_path: str | None = None
    # pass / fail once settled, null before.
    verdict: str | None = None
    # The settlement's warn and fail findings on this scenario (a cap that
    # did not bind, a change that did not land, an assert that failed);
    # empty before settlement and on a clean pass.
    findings: list[Finding] = Field(default_factory=list)


class AgentRunCancelResponse(BaseModel):
    run_id: UUID
    status: str
    # False when the run had already settled.
    cancelled: bool
    # True when a worker holds the run, so only the cancel flag is set.
    cancelling: bool


class AgentRunJob(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    snakemake_job_id: int
    rule: str
    wildcards: dict[str, Any] | None = None
    status: str
    started_at: datetime | None = None
    finished_at: datetime | None = None


class AgentRunStatusResponse(BaseModel):
    run_id: UUID
    status: str
    kind: str
    # A cancel is requested and the worker has not settled the run yet.
    cancelling: bool
    exit_code: int | None = None
    jobs_finished: int | None = None
    total_job_count: int | None = None
    completed_at: datetime | None = None
    # A bundle run's submission: its model, index, every scenario with the
    # network it produced, the submission's verdict once settled and the
    # scenarios the workflow itself reported failed, for the results
    # analyst and the diagnostician; null / empty for any other run.
    model: str | None = None
    submission: int | None = None
    scenarios: list[AgentRunScenario] = Field(default_factory=list)
    verdict: str | None = None
    failed_scenarios: list[str] = Field(default_factory=list)
    # The run's configfile, workdir-relative, for a dry run of the same
    # config; a bundle run's scenarios file and sharing decision beside it.
    configfile: str | None = None
    scenarios_file: str | None = None
    shared_resources: AgentSharedResources | None = None
    # The files the submission staged in its directory; empty for a
    # config-only submission and for any other run.
    staged_files: list[AgentStagedFile] = Field(default_factory=list)
    # Set only when a forced terminal fires, null for a run that ended
    # through its own natural report.
    status_reason: str | None = None
    # True for a job-reported terminal run that emitted no events at all.
    telemetry_missing: bool | None = None
    # The first failure's exception line, null unless the run's `error` event fired.
    error: str | None = None
    # The run's earliest failed job, null for a run with no FAILED job row.
    failed_job: RunJobFailure | None = None
    # Every failed job, earliest first, with its exception and traceback,
    # capped in count and traceback size.
    failed_jobs: list[RunJobFailure] = Field(default_factory=list)
    # Jobs executing now, then the last few finished ones, newest first.
    running_jobs: list[AgentRunJob] = Field(default_factory=list)
    recent_jobs: list[AgentRunJob] = Field(default_factory=list)
    # Last `log_lines` console lines when asked for; a failed run's failure
    # tail (the resume message's lines) otherwise. Null without either.
    log_tail: str | None = None
    # False for a UI-started run or one another session dispatched.
    dispatched_by_session: bool

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return run_ref(self.run_id)


class AgentNetworkSnapshots(BaseModel):
    count: int
    start: str | None = None
    end: str | None = None
    freq: str | None = None


class AgentNetworkListed(BaseModel):
    """One project network as the agent and the landing block see it."""

    # The project-relative record path, the key every network tool takes.
    path: str
    name: str
    # Read off the record's output frames: optimised capacities or flows.
    solved: bool
    run_id: UUID | None = None
    snapshots: AgentNetworkSnapshots | None = None
    bus_carriers: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return network_ref(self.path)


class AgentStatisticSpec(BaseModel):
    """One statistic of a batch, keyed by the caller; `resample` a pandas rule.

    `drop` leaves the listed carriers' rows out; `groups` sums the rows into
    named groups by carrier, or, as `"use_sector"`, into the sector each
    carrier serves on the `bus_carrier` the parameters name (its consumers,
    with the fuel's own transport, storage and supply left out).
    """

    key: str = Field(min_length=1, max_length=64)
    statistic: StatisticName
    parameters: dict[str, Any] = Field(default_factory=dict)
    resample: str | None = Field(default=None, max_length=8)
    drop: list[str] | None = Field(default=None, max_length=200)
    groups: dict[str, list[str]] | Literal["use_sector"] | None = None


class AgentNetworkStatisticsRequest(BaseModel):
    # Project-relative record paths from the networks listing.
    paths: list[str] = Field(min_length=1, max_length=MAX_AGENT_STATISTICS_NETWORKS)
    specs: list[AgentStatisticSpec] = Field(min_length=1, max_length=MAX_BATCH_SPECS)


class AgentNetworkStatisticsResponse(BaseModel):
    """Per key, `{"ok": serialized frame}` or `{"error": what to change}`."""

    results: dict[str, dict[str, Any]]


# Longer than this is too long to even parse: the schema's own 422.
QUERY_SQL_MAX_CHARS = 4000


class AgentNetworkQuery(BaseModel):
    path: str
    sql: str = Field(min_length=1, max_length=QUERY_SQL_MAX_CHARS)


class AgentNetworkQueryResponse(BaseModel):
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    views: list[str]


class AgentWorkflowClonedResponse(BaseModel):
    status: Literal["pending"] = "pending"
    task_id: str
    monitor_id: UUID


class AgentLiveRunResponse(BaseModel):
    """The run currently blocking workdir writes, all null when idle."""

    run_id: UUID | None
    status: str | None
    name: str | None
    cancellable: bool


class AgentWorkflowConfigsResponse(BaseModel):
    """The workflow clone's own config files, workdir-relative POSIX paths."""

    configs: list[str]


class AgentBackendCreatedResponse(BaseModel):
    """The entry written, and whether the cluster's Snakemake profile was found."""

    name: str
    entry: str
    profile_found: bool
    profile_hint: str | None


class AgentBundleSubmitRequest(BaseModel):
    """Submit the session's bundle, optionally naming the backend. With
    `submission`, dispatch that staged submission instead of staging anew."""

    backend: str | None = None
    submission: int | None = None


class AgentBundleStageResponse(BaseModel):
    """A submission materialized in its own dir, not yet dispatched: what the
    agent dry-runs before `submit`."""

    submission: int
    model: str
    configfile: str
    scenarios_file: str
    run_names: list[str]
    targets: list[str]
    # The profile's flags plus the targets, what the run hands snakemake.
    snakemake_args: list[str]
    shared_resources: AgentSharedResources
    manifest_path: str
    staged_files: list[AgentStagedFile] = Field(default_factory=list)
    bundle_sha256: str


class AgentBundleSubmitResponse(BaseModel):
    """A submitted bundle: the one run that carries every scenario."""

    submission: int
    model: str
    run_id: UUID
    name: str
    status: RunStatus
    configfile: str
    scenarios_file: str
    run_names: list[str]
    targets: list[str]
    shared_resources: AgentSharedResources
    manifest_path: str
    staged_files: list[AgentStagedFile] = Field(default_factory=list)
    # The run monitor armed on the dispatched run, which wakes the session.
    monitor_id: UUID

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return run_ref(self.run_id)


class AgentVerifyPath(BaseModel):
    """One verify network of a scenario, workdir-relative."""

    stage: str
    path: str


class AgentBundlePreviewResponse(BaseModel):
    """What the next submit would dispatch, or why it would not.

    `passed` false carries the gate's findings and no submission fields;
    true carries the folded base config and scenarios file as text, the
    targets, every scenario's verify paths, the sharing decision and the
    snakemake arguments, exactly as submit would write them.
    """

    passed: bool
    findings: list[Finding] = Field(default_factory=list)
    submission: int | None = None
    model: str | None = None
    run_names: list[str] = Field(default_factory=list)
    config_text: str | None = None
    scenarios_text: str | None = None
    targets: list[str] = Field(default_factory=list)
    verify: dict[str, list[AgentVerifyPath]] = Field(default_factory=dict)
    shared_resources: AgentSharedResources | None = None
    snakemake_args: list[str] = Field(default_factory=list)
    # The files submit would stage in the submission directory.
    staged_files: list[AgentStagedFile] = Field(default_factory=list)
