"""Application configuration.

Settings build in layers: field defaults, then stored overrides for fields that
are not `boot` and not set by the environment, then the environment (process env
and `.env`) on top. No setting is env-only by mode. Each field carries a `scope`
(the modes that may set it) and an `editable` class (`boot`, `restart` or `live`).
"""

import logging
import types
import typing
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, Self, cast

from platformdirs import user_data_dir
from pydantic import (
    BaseModel,
    Field,
    PrivateAttr,
    SecretStr,
    ValidationError,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from knowledge import Registry, default_root

logger = logging.getLogger(__name__)

API_V1_PREFIX = "/api/v1"
SESSION_COOKIE_NAME = "pypsa_session"

# Sentinel value: when database_url equals this, it is derived from data_dir.
DERIVED_DATABASE_URL = "__derived_from_data_dir__"


Scope = Literal["both", "server", "local"]
SCOPES: tuple[Scope, ...] = ("both", "server", "local")

# `boot` is env or default only, `restart` is read at startup, `live` at the next read.
Editable = Literal["boot", "restart", "live"]
EDITABLE_CLASSES: tuple[Editable, ...] = ("boot", "restart", "live")

# Local runs on the user's own machine, so its limits are looser than the server's.
AGENT_LIMIT_DEFAULTS: dict[str, dict[str, int]] = {
    "local": {
        "agent_tool_call_budget": 60,
        "agent_exec_timeout": 600,
        "agent_turn_timeout": 1800,
        "agent_exec_output_cap": 262144,
    },
    "server": {
        "agent_tool_call_budget": 25,
        "agent_exec_timeout": 120,
        "agent_turn_timeout": 600,
        "agent_exec_output_cap": 32768,
    },
}


def _limit_default(name: str) -> Any:
    """Default factory returning the limit for the validated mode."""
    return lambda data: AGENT_LIMIT_DEFAULTS[data["mode"]][name]


# The job kinds a worker can claim, one per business row type.
JobKind = Literal[
    "run",
    "clone",
    "turn",
    "settle",
    "delivery",
    "reconcile",
    "fill",
    "publish",
    "proposal",
]
JOB_KINDS: tuple[JobKind, ...] = (
    "run",
    "clone",
    "turn",
    "settle",
    "delivery",
    "reconcile",
    "fill",
    "publish",
    "proposal",
)
# The lanes an operator names in WORKER_KINDS and caps, each job kind counts under one.
Capacity = Literal["run", "task", "turn"]
WORKER_KIND_NAMES: tuple[Capacity, ...] = ("run", "task", "turn")

# Database pool settings (PostgreSQL only)
DB_POOL_SIZE = 20
DB_MAX_OVERFLOW = 30
DB_POOL_TIMEOUT = 30
DB_POOL_RECYCLE = 3600


class LlmPrice(BaseModel):
    """One model's price in the billing currency per million tokens.

    Defined here, not in ``schemas``, because settings imports no backend module.
    """

    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cache_read: float = Field(default=0, ge=0)
    cache_write: float = Field(default=0, ge=0)


class Settings(BaseSettings):
    """Process configuration, built in layers.

    Mode becomes policy only here, as derived values and properties on this class.
    """

    _runs_enabled: bool = PrivateAttr()

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        env_ignore_empty=True,
        frozen=True,
    )

    # Application
    mode: Literal["local", "server"] = Field(
        default="local",
        description=(
            "Deployment mode. local is single-user on SQLite, "
            "server is multi-user on PostgreSQL."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "boot",
            "category": "Application",
        },
    )
    upstream_url: str = Field(
        default="",
        description=(
            "URL of the hosted pypsa-app instance this local install consumes "
            "services from (today: shared content store reads)."
        ),
        json_schema_extra={
            "scope": "local",
            "editable": "live",
            "category": "Application",
        },
    )
    base_url: str = Field(
        default="http://localhost:5173",
        description="Publicly accessible URL of the application",
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Application",
        },
    )
    data_dir: str = Field(
        default_factory=lambda: user_data_dir("pypsa-app", "PyPSA"),
        description=(
            "File storage directory to store application data and network files"
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "boot",
            "category": "Application",
        },
    )

    projects_root: str | None = Field(
        default=None,
        description=(
            "Root directory for project workdirs. "
            "Defaults to a directory inside data_dir."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Application",
        },
    )

    store_dir: str | None = Field(
        default=None,
        description=(
            "Directory of the content-addressed store for run files fetched from "
            "compute backends. Defaults to a directory inside data_dir."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Application",
        },
    )

    files_index_hash_budget: float = Field(
        default=30.0,
        ge=0,
        description=(
            "Seconds a collect may spend hashing files on a compute backend while "
            "indexing its mirror. Files left unhashed are hashed on first fetch."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "category": "Application",
        },
    )

    files_claim_wait: float = Field(
        default=30.0,
        ge=0,
        description=(
            "Seconds a request waits for another request's fetch of the same file "
            "before it answers that the file is remote."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "category": "Application",
        },
    )

    files_inline_fetch_mib: int = Field(
        default=256,
        ge=0,
        description=(
            "Largest total size in MiB of backend-only files a request fetches "
            "inline. A larger request answers that the files are remote."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "category": "Application",
        },
    )

    files_fetch_cap_mib: int = Field(
        default=20480,
        ge=0,
        description=(
            "Hard cap in MiB on the total size of backend-only files one request may "
            "bring to the hub. A larger request answers too large."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "category": "Application",
        },
    )

    map_style_url: str = Field(
        default="https://tiles.openfreemap.org/styles/positron",
        description="MapLibre style URL used for the map in light mode",
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "category": "Application",
        },
    )
    map_style_url_dark: str = Field(
        default="https://tiles.openfreemap.org/styles/dark",
        description="MapLibre style URL used for the map in dark mode",
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "category": "Application",
        },
    )
    default_model: str = Field(
        default="pypsa-eur",
        description=(
            "Registry model id a new project is bound to when its creation "
            "names none, and the Projects page model select's preselection."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "category": "Application",
        },
    )
    knowledge_dir: str | None = Field(
        default=None,
        description=(
            "Registry root (holding `general/` and `models/`) to read the "
            "assistant's knowledge base from instead of the bundled one, e.g. "
            "from a checkout. Read in place, cards are re-read on every call."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "category": "Application",
        },
    )
    cors_origins: str = Field(
        default="http://localhost:5173,http://localhost:5174",
        description=(
            "Comma-separated list of allowed CORS origins for the separate frontend"
        ),
        json_schema_extra={
            "control": "list",
            "scope": "server",
            "editable": "restart",
            "category": "Application",
        },
    )

    @property
    def data_dir_path(self) -> Path:
        """Computed absolute path to data directory"""
        return Path(self.data_dir).resolve()

    @property
    def projects_path(self) -> Path:
        """Project workdirs root, explicit value or a directory under data_dir."""
        if self.projects_root:
            return Path(self.projects_root)
        return self.data_dir_path / "projects"

    @property
    def store_path(self) -> Path:
        """Content store root, explicit value or a directory under data_dir."""
        if self.store_dir:
            return Path(self.store_dir)
        return self.data_dir_path / "store"

    @property
    def knowledge_path(self) -> Path:
        """Root of the knowledge base: `knowledge_dir` if set, else the bundled tree."""
        if self.knowledge_dir:
            return Path(self.knowledge_dir).expanduser().resolve()
        return default_root()

    @property
    def runs_path(self) -> Path:
        """Root of the app-side per-run console log storage."""
        return self.data_dir_path / "runs"

    @property
    def scratch_path(self) -> Path:
        """Directory for short-lived per-request temp files such as exports."""
        return self.data_dir_path / "scratch"

    # Observability
    log_format: Literal["text", "json"] | None = Field(
        default=None,
        description=(
            "Log line format. Defaults to json in server mode, text in local mode."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "boot",
            "category": "Observability",
        },
    )
    sentry_dsn: str | None = Field(
        default=None,
        description="Sentry DSN. Unset disables error tracking entirely.",
        json_schema_extra={
            "scope": "server",
            "editable": "boot",
            "category": "Observability",
        },
    )
    sentry_environment: str = Field(
        default="production",
        description="Sentry environment tag.",
        json_schema_extra={
            "scope": "server",
            "editable": "boot",
            "category": "Observability",
        },
    )

    telemetry_level: Literal["off", "metadata", "content"] = Field(
        default="off",
        description=(
            "What assistant tracing exports. off exports nothing, whatever the "
            "OTEL endpoint says. metadata exports span names, timings, token "
            "counts, tool names and salted user and project hashes, no prompt, "
            "tool argument, tool result or message content. content also exports "
            "that content, for an instance whose users have been told. "
            "Any level other than off needs TELEMETRY_SALT."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "boot",
            "category": "Observability",
        },
    )
    telemetry_salt: SecretStr | None = Field(
        default=None,
        description=(
            "Per-instance secret that keys the user and project id hashes in "
            "exported traces. Required when TELEMETRY_LEVEL is not off."
        ),
        json_schema_extra={
            "secret": True,
            "scope": "both",
            "editable": "boot",
            "category": "Observability",
        },
    )

    @model_validator(mode="after")
    def check_telemetry_salt(self) -> Self:
        salt = self.telemetry_salt
        if self.telemetry_level != "off" and (
            salt is None or not salt.get_secret_value()
        ):
            msg = "TELEMETRY_LEVEL other than off requires TELEMETRY_SALT to be set"
            raise ValueError(msg)
        return self

    @property
    def resolved_log_format(self) -> Literal["text", "json"]:
        """log_format if set, else json in server mode, text in local mode."""
        if self.log_format is not None:
            return self.log_format
        return "text" if self.is_local else "json"

    # Database
    database_url: str = Field(
        default=DERIVED_DATABASE_URL,
        description=(
            "Database URL (SQLite and PostgreSQL are supported). "
            "Defaults to a SQLite file inside data_dir."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "boot",
            "category": "Database",
        },
    )

    db_reset_on_drift: bool = Field(
        default=False,
        description=(
            "On boot, drop and recreate the schema instead of refusing when the "
            "database is stamped with an unknown revision. For disposable "
            "greenfield stacks (dev.pypsa.org) only, never production data."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "boot",
            "category": "Database",
        },
    )

    # Authentication
    session_ttl: int = Field(
        default=604800,
        description="Session time-to-live in seconds (default: 7 days)",
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Authentication",
        },
    )

    auth_registration_enabled: bool = Field(
        default=False,
        description="Allow self-service account registration in server mode.",
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Authentication",
        },
    )
    auth_registration_approval: bool = Field(
        default=True,
        description=(
            "Require admin approval before a self-registered account can sign "
            "in. Off activates new accounts immediately."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Authentication",
            "depends_on": "auth_registration_enabled",
        },
    )

    oidc_issuer_url: str | None = Field(
        default=None,
        description=(
            "OIDC provider issuer URL (e.g. https://accounts.example.com). "
            "Enables SSO login when set together with the client id and secret."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Authentication",
        },
    )
    oidc_client_id: str | None = Field(
        default=None,
        description="OIDC client id registered with the provider.",
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Authentication",
            "depends_on": "oidc_issuer_url",
        },
    )
    oidc_client_secret: str | None = Field(
        default=None,
        description="OIDC client secret registered with the provider.",
        json_schema_extra={
            "secret": True,
            "scope": "server",
            "editable": "restart",
            "category": "Authentication",
            "depends_on": "oidc_issuer_url",
        },
    )
    oidc_provider_name: str = Field(
        default="SSO",
        description="Label shown on the SSO login button.",
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Authentication",
            "depends_on": "oidc_issuer_url",
        },
    )
    oidc_jit_enabled: bool = Field(
        default=True,
        description=(
            "Provision a new user on first OIDC login. Off requires a user with "
            "a matching federated identity to already exist."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Authentication",
            "depends_on": "oidc_issuer_url",
        },
    )
    oidc_only: bool = Field(
        default=False,
        description=("Disable password login."),
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Authentication",
            "depends_on": "oidc_issuer_url",
        },
    )
    oidc_initial_admin: str | None = Field(
        default=None,
        description="Email of the OIDC user to promote to admin on first login.",
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Authentication",
            "depends_on": "oidc_issuer_url",
        },
    )

    @property
    def is_local(self) -> bool:
        return self.mode == "local"

    @property
    def data_dir_private(self) -> bool:
        """Local mode keeps the data dir and database readable by the owner only."""
        return self.mode == "local"

    @property
    def redis_enabled(self) -> bool:
        """Redis backs the cache, sessions and the turn log when a URL is set."""
        return self.redis_url is not None

    @property
    def backends_editable(self) -> bool:
        """The app may edit its own backends file, server mode leaves it to ops."""
        return self.mode == "local"

    @property
    def data_dir_confined(self) -> bool:
        """File paths must stay under `data_dir`, except in local mode."""
        return self.mode == "server"

    @property
    def serves_publicly(self) -> bool:
        """The CLI binds all interfaces, opens no browser and adopts no TARGET."""
        return self.mode == "server"

    @property
    def auth_enabled(self) -> bool:
        """Auth is on in server mode, off in local mode."""
        return self.mode == "server"

    @property
    def local_files_enabled(self) -> bool:
        """The app may browse and register directories on the user's disk."""
        return self.mode == "local"

    @property
    def feedback_inbox_enabled(self) -> bool:
        """The app stores feedback and turn ratings."""
        return self.mode == "server"

    @property
    def oidc_enabled(self) -> bool:
        """OIDC needs an issuer, client id and secret."""
        return bool(
            self.oidc_issuer_url and self.oidc_client_id and self.oidc_client_secret
        )

    @property
    def runs_enabled(self) -> bool:
        """Whether runs are on, decided once at construction (`decide_runs_enabled`)."""
        return self._runs_enabled

    @property
    def ratelimit_active(self) -> bool:
        """Rate limiting only applies in server mode."""
        return self.mode == "server" and self.ratelimit_enabled

    # Networks
    max_upload_size_mb: int = Field(
        default=2000,
        description="Maximum network file upload size in megabytes",
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Networks",
        },
    )
    record_cache_size: int = Field(
        default=8,
        ge=1,
        description=(
            "Open network records kept per process; "
            "eviction drops the least recently opened one, closing it once idle."
        ),
        json_schema_extra={"scope": "both", "editable": "boot", "category": "Networks"},
    )

    # Worker
    worker_kinds: str = Field(
        default="run,task,turn",
        description=(
            "Comma-separated capacities this worker claims, a subset of "
            "'run', 'task' and 'turn'."
        ),
        json_schema_extra={
            "control": "list",
            "scope": "both",
            "editable": "restart",
            "category": "Worker",
        },
    )
    worker_runs: int = Field(
        default=2,
        ge=0,
        description=(
            "How many workflow runs one worker executes at once. Every run, "
            "local or HPC, only launches and polls a compute backend job, so "
            "a server worker can afford more than one. 0 never claims runs."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "restart",
            "category": "Worker",
        },
    )
    worker_tasks: int = Field(
        default=2,
        ge=0,
        description=(
            "How many short tasks (workflow clones, network reconciles) one "
            "worker executes at once. 0 never claims tasks."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "restart",
            "category": "Worker",
        },
    )
    worker_turns: int = Field(
        default=4,
        ge=0,
        description=(
            "How many agent turns one worker executes at once. Turns run in "
            "the worker process and mostly wait on the model. 0 never claims "
            "turns."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "restart",
            "category": "Worker",
        },
    )

    # Runs
    run_sync_interval: float = Field(
        default=10.0,
        description=(
            "Interval in seconds between background run-reconciliation cycles "
            "(the crash net that catches a run whose flow never got to report "
            "its own terminal status)"
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Runs",
        },
    )
    pixi_path: str = Field(
        default="pixi",
        description=(
            "Pixi executable the local compute backend and the assistant's "
            "snakemake dry run use in-process. A bare name is resolved via "
            "PATH; a full path bypasses PATH lookup."
        ),
        json_schema_extra={"scope": "both", "editable": "live", "category": "Runs"},
    )
    run_max_queue_age: int = Field(
        default=1800,
        description=(
            "Maximum seconds a run may stay QUEUED before the reconcile loop "
            "fails the run with a 'no worker' reason"
        ),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )
    run_max_duration: int = Field(
        default=259200,
        description=(
            "Maximum seconds a run may stay RUNNING before it is stopped and "
            "failed: the run's own supervisor stops it locally, the reconcile "
            "loop fails it"
        ),
        json_schema_extra={"scope": "both", "editable": "live", "category": "Runs"},
    )
    callback_url_allowed_domains: str = Field(
        default="",
        description=(
            "Comma-separated list of allowed domains for run callback URLs "
            "(e.g. hooks.myorg.dev,example.com). "
            "Callbacks are rejected unless the host matches. "
            "Empty disables callbacks entirely."
        ),
        json_schema_extra={
            "control": "list",
            "scope": "server",
            "editable": "live",
            "category": "Runs",
        },
    )

    @property
    def resolved_callback_domains(self) -> list[str]:
        """CALLBACK_URL_ALLOWED_DOMAINS as a list, entries stripped and lowercased.

        Hostnames are case-insensitive and the URL parser lowercases the
        request host, so a capitalised entry must still match.
        """
        if not self.callback_url_allowed_domains:
            return []
        return [
            d.strip().lower()
            for d in self.callback_url_allowed_domains.split(",")
            if d.strip()
        ]

    store_bucket_endpoint: str | None = Field(
        default=None,
        description="S3 endpoint URL of the shared content store bucket.",
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Runs",
        },
    )
    store_bucket_name: str | None = Field(
        default=None,
        description="Name of the shared content store bucket.",
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Runs",
        },
    )
    store_bucket_access_key_id: str | None = Field(
        default=None,
        description="Access key id for the shared content store bucket.",
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Runs",
        },
    )
    store_bucket_secret_access_key: str | None = Field(
        default=None,
        description="Secret access key for the shared content store bucket.",
        json_schema_extra={
            "secret": True,
            "scope": "server",
            "editable": "restart",
            "category": "Runs",
        },
    )
    store_bucket_region: str = Field(
        default="garage",
        description="Signing region of the shared content store bucket.",
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Runs",
        },
    )
    store_presign_seconds: int = Field(
        default=3600,
        ge=60,
        description="Lifetime in seconds of presigned bucket URLs.",
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Runs",
        },
    )
    store_part_size: int = Field(
        default=5 * 1024**3,
        ge=1,
        description=(
            "Largest single object in bytes in the shared content store; the "
            "store keeps blobs above it as chunks of this size. The default "
            "is the AWS single-PUT limit, Garage accepts larger values."
        ),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )
    store_lazy_min_bytes: int = Field(
        default=16 * 1024**2,
        ge=0,
        description=(
            "Smallest linked file in bytes the hub keeps as a dangling link into "
            "the tier when it materialises a project; it is fetched from the "
            "shared content store when someone opens it. Smaller files and "
            "git-tracked files are fetched up front."
        ),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )
    run_token_grace: int = Field(
        default=3600,
        ge=0,
        description=("Seconds a run bearer token stays valid after its run finishes."),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )
    store_exclude: list[str] = Field(
        default=[],
        description=(
            "Workdir path patterns excluded from every snapshot, as a JSON list "
            "of fnmatch patterns. A pattern also excludes everything under a "
            "matching directory, so `results` covers a whole directory. This is "
            "the one way to keep paths out of the store."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Runs",
        },
    )
    store_upstream: str | None = Field(
        default=None,
        description="Retired, renamed to UPSTREAM_URL.",
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "renamed_to": "upstream_url",
        },
    )

    @property
    def store_bucket_enabled(self) -> bool:
        """The bucket exists exactly in server mode, which requires it."""
        return not self.is_local

    @property
    def run_tokens_enabled(self) -> bool:
        """Run bearer tokens exist exactly when the bucket does."""
        return self.store_bucket_enabled

    @property
    def store_host(self) -> str:
        """host[:port] the store plugin talks to, empty when there is no store."""
        if self.store_bucket_enabled:
            return urllib.parse.urlparse(self.base_url).netloc
        if self.is_local:
            return urllib.parse.urlparse(self.upstream_url).netloc
        return ""

    def _missing_bucket_settings(self) -> list[str]:
        parts = {
            "STORE_BUCKET_ENDPOINT": self.store_bucket_endpoint,
            "STORE_BUCKET_NAME": self.store_bucket_name,
            "STORE_BUCKET_ACCESS_KEY_ID": self.store_bucket_access_key_id,
            "STORE_BUCKET_SECRET_ACCESS_KEY": self.store_bucket_secret_access_key,
        }
        return [k for k, v in parts.items() if not v]

    @model_validator(mode="after")
    def validate_bucket_set(self) -> Self:
        if self.is_local:  # validate_mode_matrix rejects them with a clearer error
            return self
        missing = self._missing_bucket_settings()
        if missing:
            msg = f"Server mode requires the bucket, missing: {', '.join(missing)}"
            raise ValueError(msg)
        return self

    backends_file: str | None = Field(
        default=None,
        description=(
            "Path to a YAML file declaring compute backends. Defaults to "
            "backends.yaml under data_dir."
        ),
        json_schema_extra={"scope": "both", "editable": "live", "category": "Runs"},
    )

    @property
    def backends_file_path(self) -> Path:
        """The explicit backends_file value, or backends.yaml under data_dir."""
        if self.backends_file:
            return Path(self.backends_file)
        return self.data_dir_path / "backends.yaml"

    # Execution
    exec_runtime: Literal["disabled", "unsafe-process", "microvm"] = Field(
        default="disabled",
        description=(
            "The runtime the exec host runs jobs and tool calls under, which "
            "this app expects it to report: 'disabled' refuses runs and tool "
            "calls, 'unsafe-process' runs them unconfined on the exec host, "
            "'microvm' runs each in an ephemeral microVM. Local mode always "
            "resolves to 'unsafe-process' (see resolved_exec_runtime)."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Execution",
        },
    )
    exec_host_url: str | None = Field(
        default=None,
        description=(
            "Base URL of the exec host that runs jobs and tool calls. "
            "Required in server mode when EXEC_RUNTIME is not 'disabled'."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Execution",
        },
    )
    exec_host_secret: str | None = Field(
        default=None,
        description=(
            "Bearer secret the exec host requires; shared with it. "
            "Required whenever EXEC_HOST_URL is set."
        ),
        json_schema_extra={
            "secret": True,
            "scope": "server",
            "editable": "restart",
            "category": "Execution",
        },
    )

    @property
    def resolved_exec_runtime(self) -> Literal["disabled", "unsafe-process", "microvm"]:
        """`exec_runtime`, pinned to 'unsafe-process' in local mode."""
        if self.is_local:
            return "unsafe-process"
        return self.exec_runtime

    @property
    def exec_active(self) -> bool:
        """Whether job and tool-call execution is available at all."""
        return self.resolved_exec_runtime != "disabled"

    # Agent
    agent_llm_api_key: str | None = Field(
        default=None,
        description="API key for the LLM provider. Optional for local endpoints.",
        json_schema_extra={
            "secret": True,
            "scope": "both",
            "editable": "live",
            "category": "Agent",
        },
    )
    agent_llm_base_url: str = Field(
        default="https://openrouter.ai/api/v1",
        description=(
            "OpenAI-compatible API base URL. OpenRouter by default, which "
            "reaches every provider through one key. "
            "OpenAI: https://api.openai.com/v1/. Ollama: http://localhost:11434/v1."
        ),
        json_schema_extra={"scope": "both", "editable": "live", "category": "Agent"},
    )
    agent_turn_timeout: int = Field(
        default_factory=_limit_default("agent_turn_timeout"),
        description="Wall clock limit in seconds for one agent turn.",
        json_schema_extra={"scope": "both", "editable": "live", "category": "Agent"},
    )
    agent_exec_timeout: int = Field(
        default_factory=_limit_default("agent_exec_timeout"),
        description="Wall clock limit in seconds for one execution tool call.",
        json_schema_extra={"scope": "both", "editable": "live", "category": "Agent"},
    )
    agent_exec_output_cap: int = Field(
        default_factory=_limit_default("agent_exec_output_cap"),
        description="Max bytes of combined stdout/stderr kept per execution call.",
        json_schema_extra={"scope": "both", "editable": "live", "category": "Agent"},
    )
    agent_exec_python: str = Field(
        default="python3",
        description="Interpreter used for the run_python tool.",
        json_schema_extra={"scope": "both", "editable": "live", "category": "Agent"},
    )
    agent_dryrun_timeout: int = Field(
        default=300,
        ge=1,
        description="Wall clock limit in seconds for one snakemake dry-run call.",
        json_schema_extra={"scope": "both", "editable": "live", "category": "Agent"},
    )
    agent_tool_call_budget: int = Field(
        default_factory=_limit_default("agent_tool_call_budget"),
        ge=1,
        description="Max tool calls in one agent turn.",
        json_schema_extra={"scope": "both", "editable": "live", "category": "Agent"},
    )
    agent_subagent_models: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Model id per subagent name, as JSON. A named subagent runs on that "
            "model instead of the turn's; each id must be in the model catalogue. "
            "Checked at boot."
        ),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Agent"},
    )
    # Redis
    redis_url: str | None = Field(
        default=None,
        description="Redis connection URL for caching (optional)",
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Redis",
        },
    )
    chart_cache_ttl: int = Field(
        default=86400,
        description=(
            "Time-to-live in seconds for the chart render Redis cache entries."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Redis",
            "depends_on": "redis_url",
        },
    )

    # Rate limiting
    ratelimit_enabled: bool = Field(
        default=True,
        description="Enable per route rate limiting.",
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Rate limiting",
        },
    )
    ratelimit_default: str = Field(
        default="120/minute",
        description="Default per key rate limit applied to all routes",
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Rate limiting",
        },
    )
    ratelimit_login: str = Field(
        default="5/minute;20/hour",
        description="Rate limit for the auth routes (setup, register, login).",
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Rate limiting",
        },
    )
    ratelimit_expensive: str = Field(
        default="60/minute;600/hour",
        description=(
            "Rate limit for the app's expensive synchronous routes "
            "(network export, statistics and chart renders)."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Rate limiting",
        },
    )
    trust_cloudflare_ip: bool = Field(
        default=False,
        description=(
            "Trust the CF-Connecting-IP header as the client IP for rate limiting. "
            "Only enable when the app sits behind a Cloudflare tunnel."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Rate limiting",
        },
    )

    # Email
    smtp_host: str | None = Field(
        default=None,
        description="SMTP server hostname (enables email notifications when set)",
        json_schema_extra={"scope": "server", "editable": "live", "category": "Email"},
    )
    smtp_port: int = Field(
        default=587,
        description="SMTP server port",
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Email",
            "depends_on": "smtp_host",
        },
    )
    smtp_username: str | None = Field(
        default=None,
        description="SMTP authentication username",
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Email",
            "depends_on": "smtp_host",
        },
    )
    smtp_password: str | None = Field(
        default=None,
        description="SMTP authentication password",
        json_schema_extra={
            "secret": True,
            "scope": "server",
            "editable": "live",
            "category": "Email",
            "depends_on": "smtp_host",
        },
    )
    smtp_use_tls: bool = Field(
        default=True,
        description="Use TLS/STARTTLS for SMTP connection",
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Email",
            "depends_on": "smtp_host",
        },
    )
    smtp_from_address: str = Field(
        default="noreply@pypsa-app.local",
        description="Sender email address for notifications",
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Email",
            "depends_on": "smtp_host",
        },
    )

    @property
    def smtp_enabled(self) -> bool:
        """Whether SMTP email notifications are configured."""
        return self.smtp_host is not None

    # Sharing
    sharing_instance_visible_enabled: bool = Field(
        default=True,
        description=(
            "Allow a project owner to mark their project instance-wide visible, "
            "granting every active user an implicit viewer role on it. Off "
            "refuses the flag everywhere: no implicit viewer, no listing, and "
            "responses report it false even where the row still carries it."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Sharing",
        },
    )
    sharing_member_lookup_enabled: bool = Field(
        default=True,
        description=(
            "Allow substring matching when a project owner searches for a user "
            "to add as a member. Off restricts a search to an exact username or "
            "email match."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Sharing",
        },
    )

    # Billing
    billing_currency: str = Field(
        default="EUR",
        description="Currency code the usage ledger and its prices are denominated in.",
        json_schema_extra={"scope": "both", "category": "Billing", "editable": "live"},
    )
    billing_llm_prices: dict[str, LlmPrice] = Field(
        default_factory=dict,
        description=(
            "LLM price per model id, as JSON, in the billing currency per million "
            'tokens: {"model-id": {"input": 3, "output": 15, "cache_read": 0.3, '
            '"cache_write": 3.75}}. A model without an entry is metered at zero.'
        ),
        json_schema_extra={"scope": "both", "category": "Billing", "editable": "live"},
    )
    billing_exec_cpu_hour_rate: float = Field(
        default=0,
        ge=0,
        description=(
            "Price of one exec-host cpu-hour in the billing currency, for run VMs, "
            "tool calls and dry runs alike."
        ),
        json_schema_extra={"scope": "both", "category": "Billing", "editable": "live"},
    )
    billing_backend_core_hour_rates: dict[str, float] = Field(
        default_factory=dict,
        description=(
            "Price of one core-hour per compute backend name, as JSON, in the "
            "billing currency. A backend without an entry is metered at zero."
        ),
        json_schema_extra={"scope": "both", "category": "Billing", "editable": "live"},
    )

    billing_enabled: bool = Field(
        default=False,
        description=(
            "Gate turns and run dispatch on each user's wallet balance, and top "
            "wallets up monthly. Off leaves usage metered but never refused."
        ),
        json_schema_extra={
            "scope": "server",
            "category": "Billing",
            "editable": "live",
        },
    )
    billing_default_monthly_credit: float | None = Field(
        default=None,
        ge=0,
        description=(
            "Monthly credit in the billing currency that seeds each new wallet. "
            "Unset gives new wallets no monthly credit."
        ),
        json_schema_extra={
            "scope": "server",
            "category": "Billing",
            "editable": "live",
        },
    )

    @model_validator(mode="after")
    def validate_worker_kinds(self) -> Self:
        unknown = sorted(set(self._parse_worker_kinds()) - set(WORKER_KIND_NAMES))
        if unknown or not self._parse_worker_kinds():
            msg = (
                f"WORKER_KINDS {self.worker_kinds!r} must name one or more of "
                f"{', '.join(WORKER_KIND_NAMES)}"
            )
            raise ValueError(msg)
        return self

    def _parse_worker_kinds(self) -> list[str]:
        return [k.strip() for k in self.worker_kinds.split(",") if k.strip()]

    @property
    def worker_kind_set(self) -> frozenset[Capacity]:
        """The capacities this worker serves."""
        return frozenset(cast("Capacity", k) for k in self._parse_worker_kinds())

    @property
    def worker_caps(self) -> dict[Capacity, int]:
        """Concurrent jobs per capacity, one capped at 0 is never claimed."""
        return {
            "run": self.worker_runs,
            "task": self.worker_tasks,
            "turn": self.worker_turns,
        }

    @model_validator(mode="after")
    def validate_knowledge_dir(self) -> Self:
        if self.knowledge_dir and not (
            (self.knowledge_path / "general" / "topics").is_dir()
            and (self.knowledge_path / "models").is_dir()
        ):
            msg = (
                f"KNOWLEDGE_DIR {self.knowledge_dir!r} has no general/topics/ or "
                "models/ directory, point it at the root of a knowledge checkout"
            )
            raise ValueError(msg)
        return self

    def _check_upstream_url(self) -> None:
        """Accept an https URL, or http for a loopback host, as the plugin does."""
        if not self.upstream_url:
            return
        parsed = urllib.parse.urlparse(self.upstream_url)
        host = parsed.hostname
        loopback = host in {"localhost", "127.0.0.1", "::1"}
        if not host or not (
            parsed.scheme == "https" or (parsed.scheme == "http" and loopback)
        ):
            msg = (
                f"UPSTREAM_URL {self.upstream_url!r} must be an https:// URL "
                "with a host, or http:// for a loopback host"
            )
            raise ValueError(msg)

    @model_validator(mode="after")
    def refuse_retired_names(self) -> Self:
        for name, field in type(self).model_fields.items():
            extra = field.json_schema_extra
            new = extra.get("renamed_to") if isinstance(extra, dict) else None
            if new and getattr(self, name) is not None:
                msg = f"{name.upper()} was renamed to {str(new).upper()}"
                raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def validate_mode_matrix(self) -> Self:
        # Must run before resolve_database_url, whose assignment would mark
        # database_url as user-set for every local-mode Settings() otherwise.
        for field in sorted(self.model_fields_set):
            scope = FIELD_SCOPES[field]
            if scope not in ("both", self.mode):
                msg = f"{field.upper()} is a {scope}-mode setting and MODE={self.mode}"
                raise ValueError(msg)
        self._check_upstream_url()
        return self

    @model_validator(mode="after")
    def validate_oidc_matrix(self) -> Self:
        oidc_parts = (
            self.oidc_issuer_url,
            self.oidc_client_id,
            self.oidc_client_secret,
        )
        if any(oidc_parts) and not all(oidc_parts):
            msg = (
                "OIDC_ISSUER_URL, OIDC_CLIENT_ID and OIDC_CLIENT_SECRET must all "
                "be set together"
            )
            raise ValueError(msg)
        if self.oidc_only and not self.oidc_enabled:
            msg = (
                "OIDC_ONLY requires OIDC_ISSUER_URL, OIDC_CLIENT_ID and "
                "OIDC_CLIENT_SECRET to be set"
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def resolve_database_url(self) -> Self:
        if self.database_url == DERIVED_DATABASE_URL:
            # A frozen model rejects attribute assignment, so write the dict.
            self.__dict__["database_url"] = (
                f"sqlite:///{self.data_dir_path}/pypsa-app.db"
            )
            # A derived value is never an explicit field.
            self.__pydantic_fields_set__.discard("database_url")
        return self

    @model_validator(mode="after")
    def decide_runs_enabled(self) -> Self:
        """Local mode always runs, server needs an exec runtime or a backends file."""
        self._runs_enabled = self.is_local or (
            self.exec_runtime != "disabled" or self.backends_file_path.exists()
        )
        return self

    @model_validator(mode="after")
    def validate_default_model(self) -> Self:
        known = Registry.open(self.knowledge_path).ids()
        if self.default_model in known:
            return self
        msg = (
            f"DEFAULT_MODEL {self.default_model!r} is not a registry model id, "
            f"known models: {', '.join(known) or 'none'}"
        )
        raise ValueError(msg)


def _field_scopes() -> dict[str, Scope]:
    """Collect each field's scope marker, rejecting fields without one."""
    scopes: dict[str, Scope] = {}
    for name, field in Settings.model_fields.items():
        extra = field.json_schema_extra
        scope = extra.get("scope") if isinstance(extra, dict) else None
        if scope not in SCOPES:
            msg = f"Settings.{name} has no valid scope marker, got {scope!r}"
            raise RuntimeError(msg)
        scopes[name] = scope
    return scopes


# Which modes may set each field, enforced by validate_mode_matrix.
FIELD_SCOPES: Mapping[str, Scope] = MappingProxyType(_field_scopes())


def _field_editable() -> dict[str, Editable]:
    """Collect each field's editable class, rejecting fields without one."""
    classes: dict[str, Editable] = {}
    for name, field in Settings.model_fields.items():
        extra = field.json_schema_extra
        editable = extra.get("editable") if isinstance(extra, dict) else None
        if editable not in EDITABLE_CLASSES:
            msg = f"Settings.{name} has no valid editable marker, got {editable!r}"
            raise RuntimeError(msg)
        classes[name] = editable
    return classes


FIELD_EDITABLE: Mapping[str, Editable] = MappingProxyType(_field_editable())


Control = Literal[
    "boolean", "integer", "number", "string", "enumeration", "list", "json", "secret"
]


def _extra(name: str) -> dict[str, Any]:
    extra = Settings.model_fields[name].json_schema_extra
    return extra if isinstance(extra, dict) else {}


def is_retired(name: str) -> bool:
    """Whether the field is retired (carries a `renamed_to` marker)."""
    return name in Settings.model_fields and "renamed_to" in _extra(name)


FIELD_SECRETS: frozenset[str] = frozenset(
    name for name in Settings.model_fields if _extra(name).get("secret") is True
)

# Each category in order of its first field.
FIELD_CATEGORIES: tuple[str, ...] = tuple(
    dict.fromkeys(
        str(_extra(name)["category"])
        for name in Settings.model_fields
        if "category" in _extra(name)
    )
)

_ACRONYMS = {
    "llm": "LLM",
    "url": "URL",
    "oidc": "OIDC",
    "cors": "CORS",
    "smtp": "SMTP",
    "api": "API",
    "id": "ID",
    "db": "DB",
    "mib": "MiB",
    "dsn": "DSN",
}


def _unwrapped(annotation: Any) -> Any:
    """The annotation with `Optional` removed."""
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return annotation


def field_nullable(name: str) -> bool:
    """Whether the field's type admits `None`."""
    annotation = Settings.model_fields[name].annotation
    return type(None) in typing.get_args(annotation)


_SCALAR_CONTROLS: dict[Any, Control] = {
    bool: "boolean",
    int: "integer",
    float: "number",
    SecretStr: "secret",
    dict: "json",
    list: "json",
}


def field_control(name: str) -> tuple[Control, tuple[str, ...] | None]:
    """The control type for the field, plus the options of an enumeration."""
    if name in FIELD_SECRETS:
        return "secret", None
    annotation = _unwrapped(Settings.model_fields[name].annotation)
    if typing.get_origin(annotation) is Literal:
        return "enumeration", tuple(str(v) for v in typing.get_args(annotation))
    if annotation is str:
        return ("list" if _extra(name).get("control") == "list" else "string"), None
    control = _SCALAR_CONTROLS.get(typing.get_origin(annotation) or annotation)
    if control is None:
        msg = f"Settings.{name} has an annotation with no control: {annotation!r}"
        raise RuntimeError(msg)
    return control, None


def field_category(name: str) -> str:
    """The category the field is grouped under, empty for a retired field."""
    return str(_extra(name).get("category", ""))


def env_var(name: str) -> str:
    """The environment variable name, as the model has no prefix or aliases."""
    return name.upper()


def field_label(name: str) -> str:
    """Sentence case of the snake-case name, acronyms uppercased."""
    words = [_ACRONYMS.get(w, w) for w in name.split("_")]
    first = words[0]
    if first == name.split("_", maxsplit=1)[0]:
        words[0] = first.capitalize()
    return " ".join(words)


def out_of_scope_fields(mode: Literal["local", "server"]) -> frozenset[str]:
    """Fields that must not be set explicitly under this mode."""
    return frozenset(
        name for name, scope in FIELD_SCOPES.items() if scope not in ("both", mode)
    )


_installed: Settings | None = None
# Fields set explicitly by the environment or a test override, which pin them.
_base: dict[str, Any] = {}
_overrides: dict[str, Any] = {}
_boot_restart: dict[str, Any] = {}


def current() -> Settings:
    """The installed settings, built from the environment on first use."""
    if _installed is None:
        boot_base()
    return cast("Settings", _installed)


def _explicit(instance: Settings) -> dict[str, Any]:
    return {name: getattr(instance, name) for name in instance.model_fields_set}


def install(instance: Settings) -> None:
    """Make this instance the process-wide settings, pinning its explicit fields."""
    global _installed, _base, _overrides, _boot_restart  # noqa: PLW0603
    _installed = instance
    _base = _explicit(instance)
    _overrides = {}
    _boot_restart = {}


def boot_base() -> Settings:
    """Build the settings from process env and `.env` and install them."""
    instance = Settings()
    install(instance)
    return instance


def _base_mode(base: Mapping[str, Any]) -> Literal["local", "server"]:
    default = Settings.model_fields["mode"].get_default()
    return cast("Literal['local', 'server']", base.get("mode", default))


def _filter_overrides(
    overrides: Mapping[str, Any], base: Mapping[str, Any]
) -> dict[str, Any]:
    """The overrides that may apply, warning for each dropped one."""
    out_of_scope = out_of_scope_fields(_base_mode(base))
    applied: dict[str, Any] = {}
    for name, value in overrides.items():
        if name not in FIELD_EDITABLE:
            reason = "unknown setting"
        elif FIELD_EDITABLE[name] == "boot":
            reason = "a boot setting, set it in the environment"
        elif name in base:
            reason = "pinned by the environment"
        elif name in out_of_scope:
            reason = f"not valid in {_base_mode(base)} mode"
        else:
            applied[name] = value
            continue
        logger.warning("Ignoring stored override %s: %s", name, reason)
    return applied


def _build_with(
    overrides: Mapping[str, Any],
    base: Mapping[str, Any],
    *,
    at_boot: bool,
) -> tuple[Settings, dict[str, Any]]:
    """Build over `base`, or over `base` alone when the overrides do not validate.

    Returns the model and the overrides it holds. Without overrides an invalid
    base raises.
    """
    applied = _filter_overrides(overrides, base)
    effective = dict(applied)
    if not at_boot:
        for name in applied:
            if FIELD_EDITABLE[name] == "restart":
                effective.pop(name)
        effective |= {k: v for k, v in _boot_restart.items() if k not in base}
    if not effective:
        return Settings(**base), applied
    try:
        return Settings(**{**effective, **base}), applied
    except ValidationError as exc:
        logger.error("Stored settings overrides do not validate: %s", exc)  # noqa: TRY400
        raise _OverridesInvalidError from exc


class _OverridesInvalidError(Exception):
    """The stored overrides do not validate over the base."""


def install_layered(overrides: Mapping[str, Any], *, at_boot: bool) -> Settings:
    """Build defaults, then the overrides that may apply, then the base, and
    install the result.

    Unknown, `boot`, pinned and out-of-scope overrides are dropped with a warning.
    On a rebuild (`at_boot=False`) `restart` fields keep the values the process
    started with. An override set that fails validation falls back to the base at
    boot and leaves the installed model in place on a rebuild.
    """
    global _installed, _overrides, _boot_restart  # noqa: PLW0603
    try:
        instance, applied = _build_with(overrides, _base, at_boot=at_boot)
    except _OverridesInvalidError:
        if not at_boot:
            return current()
        instance, applied = Settings(**_base), {}
    _installed = instance
    _overrides = applied
    if at_boot:
        _boot_restart = {
            k: v for k, v in applied.items() if FIELD_EDITABLE[k] == "restart"
        }
    return instance


def install_overrides(**overrides: object) -> Settings:
    """Pin the overrides on top of the current base and rebuild.

    The kwargs count as set by the environment. A validation error propagates and
    leaves the installed settings untouched.
    """
    global _installed, _base, _overrides  # noqa: PLW0603
    current()
    new_base = _base | overrides
    instance = Settings(**new_base)
    if _overrides or _boot_restart:
        try:
            instance, applied = _build_with(_overrides, new_base, at_boot=False)
        except _OverridesInvalidError:
            applied = {}
        _overrides = applied
    _base = new_base
    _installed = instance
    return instance


def build_candidate(overrides: Mapping[str, Any]) -> Settings:
    """Build with every override, `restart` included, and install nothing.

    A `ValidationError` propagates.
    """
    return Settings(**(dict(overrides) | _base))


def pinned_fields() -> frozenset[str]:
    """The fields the environment sets, whose overrides are ignored."""
    return frozenset(k for k in _base if FIELD_EDITABLE.get(k) != "boot")


def field_source(name: str) -> Literal["default", "env", "override"]:
    """Where the field's effective value comes from."""
    current()
    if name in _base:
        return "env"
    if name in _overrides:
        return "override"
    return "default"


def field_default(name: str, mode: str) -> Any:
    """The field's default under this mode, so per-mode limits resolve."""
    return Settings.model_fields[name].get_default(
        call_default_factory=True, validated_data={"mode": mode}
    )


def configured_value(name: str) -> Any:
    """The value stored or in force. It differs from the installed one only for a
    `restart` override written after boot."""
    current()
    if name in _overrides:
        return _overrides[name]
    return getattr(current(), name)


def next_boot_value(name: str, mode: str) -> Any:
    """The value a fresh boot would use, the stored override else the default."""
    current()
    if name in _overrides:
        return _overrides[name]
    return field_default(name, mode)


class _SettingsProxy:
    """Forwards attribute access to the installed settings."""

    __slots__ = ()

    def __getattr__(self, name: str) -> Any:
        return getattr(current(), name)


settings = cast("Settings", _SettingsProxy())
