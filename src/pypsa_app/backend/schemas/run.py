"""Run response schemas"""

import uuid
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from pypsa_app.backend.models import RunStatus, Visibility
from pypsa_app.backend.schemas.auth import UserPublicResponse
from pypsa_app.backend.schemas.backend import BackendPublicResponse
from pypsa_app.backend.schemas.common import ListMeta
from pypsa_app.backend.settings import settings

# A plain study run, or a project's baseline reference run.
RunKind = Literal["study", "baseline"]


class RunNetworkSummary(BaseModel):
    """Lightweight summary of a network imported by a run."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str | None = None
    filename: str
    source_path: str | None = None


class RunCreate(BaseModel):
    """POST /runs request body."""

    project_id: uuid.UUID = Field(
        ...,
        description="Project the run belongs to and executes inside.",
    )
    workflow: str | None = Field(
        default=None,
        description=(
            "Git URL of the Snakemake workflow to run. Required on a project's "
            "first run to pin it, then optional and must match the pin."
        ),
    )
    git_ref: str | None = Field(
        default=None,
        description=(
            "Git branch, tag, or commit SHA to check out. "
            "Defaults to the repository's default branch."
        ),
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
    extra_files: dict[str, str] | None = Field(
        default=None,
        description=(
            "Files written into the working directory before execution. "
            "Keys are repo-relative paths, values are file contents."
        ),
    )
    env_vars: dict[str, str] | None = Field(
        default=None,
        description=(
            "Not currently supported: passing this rejects the request with a "
            "422, on every backend. Reserved until per-run environment "
            "variables have somewhere to persist."
        ),
    )
    backend_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "Snakedispatch backend that executes this run. "
            "Required when more than one backend is active."
        ),
    )
    visibility: Visibility = Field(
        default=Visibility.PRIVATE,
        description=(
            "Who can see this run. Public runs are visible to all logged-in users. "
            "Private runs only to you."
        ),
    )
    callback_url: HttpUrl | None = Field(
        default=None,
        description=(
            "Webhook invoked when the run finishes. "
            "Host must match the allowed callback domains setting."
        ),
    )

    @field_validator("callback_url")
    @classmethod
    def _validate_callback_domain(cls, v: HttpUrl | None) -> HttpUrl | None:
        if v is None:
            return v
        allowed = settings.resolved_callback_domains
        if not allowed:
            msg = "Callbacks are not enabled on this server"
            raise ValueError(msg)
        host = v.host or ""
        if not any(host == d or host.endswith(f".{d}") for d in allowed):
            msg = f"callback_url host '{host}' is not in the allowed domains"
            raise ValueError(msg)
        return v


class RunSummary(BaseModel):
    """Lightweight run representation for list endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: RunStatus
    kind: RunKind = "study"
    owner: UserPublicResponse
    visibility: Visibility = Visibility.PRIVATE
    # What the run's reach actually is, which the project overrides while
    # attached. Clients read this rather than recomputing it from the project.
    effective_visibility: Visibility = Visibility.PRIVATE
    project_id: uuid.UUID | None = None
    # Set when an agent turn created the run, so the run links back to its chat.
    agent_session_id: uuid.UUID | None = None
    backend: BackendPublicResponse
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    workflow: str
    configfile: str | None = None
    git_ref: str | None = None
    git_sha: str | None = None
    git_dirty: bool | None = None
    total_job_count: int | None = None
    jobs_finished: int | None = None
    exit_code: int | None = None
    # Whether a config snapshot was captured. The content is served separately.
    has_config_snapshot: bool = False


class RunResponse(RunSummary):
    """Full run detail returned by the API."""

    snakemake_args: list[str] | None = None
    extra_files: dict[str, str] | None = None
    callback_url: str | None = None
    networks: list[RunNetworkSummary] = []

    @field_validator("callback_url", mode="before")
    @classmethod
    def _redact_callback_url(cls, v: str | None) -> str | None:
        if not v:
            return None
        parsed = urlparse(v)
        return f"{parsed.scheme}://{parsed.hostname}/***"


class ConfigDeviation(BaseModel):
    """One config leaf whose effective value differs from the workflow default."""

    path: str
    default: Any | None = None
    current: Any | None = None


class ConfigDeviationsResponse(BaseModel):
    """Semantic config diff. Knobs the run or workspace changes vs stock defaults."""

    base_sha: str
    configfile: str
    default_config_path: str
    deviations: list[ConfigDeviation]


class RunListMeta(ListMeta):
    """Extended pagination meta with run-specific filter options."""

    statuses: list[str] | None = None
    workflows: list[str] | None = None
    owners: list[UserPublicResponse] | None = None
    git_refs: list[str] | None = None
    configfiles: list[str] | None = None
    backends: list[BackendPublicResponse] | None = None


class RunListResponse(BaseModel):
    data: list[RunSummary]
    meta: RunListMeta


class _RunUpdateBase(BaseModel):
    """Fields both the owner and the admin form can set."""

    visibility: Visibility | None = None


class RunUpdate(_RunUpdateBase):
    """An omitted ``project_id`` leaves the attachment alone, null detaches."""

    project_id: uuid.UUID | None = None


class RunAdminUpdate(_RunUpdateBase):
    """No ``project_id``: filing a run under a project is the owner's call."""

    user_id: uuid.UUID | None = None
