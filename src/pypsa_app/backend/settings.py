"""Application configuration using environment variables"""

import logging
import os
import secrets
import urllib.parse
from pathlib import Path
from typing import Any, Literal, Self, cast

from platformdirs import user_data_dir
from pydantic import Field, PrivateAttr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from pypsa_app.backend.workflows.profile import get_profile
from runner.settings import VmSettings

logger = logging.getLogger(__name__)

# The assistant's knowledge base, the zygon-knowledge submodule shipped as
# package data. Tests point at a fixture tree by monkeypatching this constant.
KNOWLEDGE_ROOT = Path(__file__).resolve().parents[1] / "knowledge"

# Set by the CLI before `uvicorn.run`, never through Settings.
LOCAL_APP_URL_ENV = "PYPSA_APP_LOCAL_APP_URL"

API_V1_PREFIX = "/api/v1"
SESSION_COOKIE_NAME = "pypsa_session"

# Sentinel value: when database_url equals this, it is derived from data_dir.
DERIVED_DATABASE_URL = "__derived_from_data_dir__"


# Database pool settings (PostgreSQL only)
DB_POOL_SIZE = 20
DB_MAX_OVERFLOW = 30
DB_POOL_TIMEOUT = 30
DB_POOL_RECYCLE = 3600


class Settings(BaseSettings):
    """Process configuration.

    Mode becomes policy only here, as derived values and properties on this class.
    """

    _vm: VmSettings = PrivateAttr()
    _runs_enabled: bool = PrivateAttr()

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        env_ignore_empty=True,
    )

    # Application
    mode: Literal["local", "server"] = Field(
        default="local",
        description=(
            "Deployment mode. local is single-user on SQLite, "
            "server is multi-user on PostgreSQL."
        ),
        json_schema_extra={"category": "Application"},
    )
    base_url: str = Field(
        default="http://localhost:5173",
        description="Publicly accessible URL of the application",
        json_schema_extra={"server_only": True, "category": "Application"},
    )
    data_dir: str = Field(
        default_factory=lambda: user_data_dir("pypsa-app", "PyPSA"),
        description=(
            "File storage directory to store application data and network files"
        ),
        json_schema_extra={"category": "Application"},
    )

    projects_root: str | None = Field(
        default=None,
        description=(
            "Root directory for project workdirs. "
            "Defaults to a directory inside data_dir."
        ),
        json_schema_extra={"server_only": True, "category": "Application"},
    )

    knowledge_dir: str | None = Field(
        default=None,
        description=(
            "Directory to read the assistant's knowledge base from instead of the "
            "bundled tree, e.g. a local zygon-knowledge checkout. Read in place, "
            "cards are re-read on every call."
        ),
        json_schema_extra={"category": "Application"},
    )

    map_style_url: str = Field(
        default="https://tiles.openfreemap.org/styles/positron",
        description="MapLibre style URL used for the map lens in light mode",
        json_schema_extra={"category": "Application"},
    )
    map_style_url_dark: str = Field(
        default="https://tiles.openfreemap.org/styles/dark",
        description="MapLibre style URL used for the map lens in dark mode",
        json_schema_extra={"category": "Application"},
    )
    default_workflow: str = Field(
        default="pypsa-eur",
        description=(
            "Workflow the agent clones when a project has none: a profiled "
            "model id or an http(s) git URL."
        ),
        json_schema_extra={"category": "Application"},
    )
    default_workflow_ref: str | None = Field(
        default=None,
        description=(
            "Ref used only when default_workflow is a raw URL; a profiled id "
            "always uses the profile's pinned ref."
        ),
        json_schema_extra={"category": "Application"},
    )
    cors_origins: str = Field(
        default="http://localhost:5173,http://localhost:5174",
        description=(
            "Comma-separated list of allowed CORS origins for the separate frontend"
        ),
        json_schema_extra={"server_only": True, "category": "Application"},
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
    def knowledge_path(self) -> Path:
        """Root of the knowledge base: `knowledge_dir` if set, else the bundled tree."""
        if self.knowledge_dir:
            return Path(self.knowledge_dir).expanduser().resolve()
        return KNOWLEDGE_ROOT

    @property
    def runs_path(self) -> Path:
        """Root of the app-side per-run console log storage."""
        return self.data_dir_path / "runs"

    # Observability
    log_format: Literal["text", "json"] | None = Field(
        default=None,
        description=(
            "Log line format. Defaults to json in server mode, text in local mode."
        ),
        json_schema_extra={"category": "Observability"},
    )
    sentry_dsn: str | None = Field(
        default=None,
        description="Sentry DSN. Unset disables error tracking entirely.",
        json_schema_extra={"server_only": True, "category": "Observability"},
    )
    sentry_environment: str = Field(
        default="production",
        description="Sentry environment tag.",
        json_schema_extra={"server_only": True, "category": "Observability"},
    )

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
        json_schema_extra={"server_only": True, "category": "Database"},
    )

    db_reset_on_drift: bool = Field(
        default=False,
        description=(
            "On boot, drop and recreate the schema instead of refusing when the "
            "database is stamped with an unknown revision. For disposable "
            "greenfield stacks (dev.pypsa.org) only, never production data."
        ),
        json_schema_extra={"server_only": True, "category": "Database"},
    )

    # Authentication
    session_ttl: int = Field(
        default=604800,
        description="Session time-to-live in seconds (default: 7 days)",
        json_schema_extra={"server_only": True, "category": "Authentication"},
    )

    auth_registration_enabled: bool = Field(
        default=False,
        description="Allow self-service account registration in server mode.",
        json_schema_extra={"server_only": True, "category": "Authentication"},
    )
    auth_registration_approval: bool = Field(
        default=True,
        description=(
            "Require admin approval before a self-registered account can sign "
            "in. Off activates new accounts immediately."
        ),
        json_schema_extra={
            "server_only": True,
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
        json_schema_extra={"server_only": True, "category": "Authentication"},
    )
    oidc_client_id: str | None = Field(
        default=None,
        description="OIDC client id registered with the provider.",
        json_schema_extra={
            "server_only": True,
            "category": "Authentication",
            "depends_on": "oidc_issuer_url",
        },
    )
    oidc_client_secret: str | None = Field(
        default=None,
        description="OIDC client secret registered with the provider.",
        json_schema_extra={
            "server_only": True,
            "category": "Authentication",
            "depends_on": "oidc_issuer_url",
        },
    )
    oidc_provider_name: str = Field(
        default="SSO",
        description="Label shown on the SSO login button.",
        json_schema_extra={
            "server_only": True,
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
            "server_only": True,
            "category": "Authentication",
            "depends_on": "oidc_issuer_url",
        },
    )
    oidc_only: bool = Field(
        default=False,
        description=(
            "Disable password login, keeping the runtime-settings escape hatch "
            "to turn it back on."
        ),
        json_schema_extra={
            "server_only": True,
            "category": "Authentication",
            "depends_on": "oidc_issuer_url",
        },
    )
    oidc_initial_admin: str | None = Field(
        default=None,
        description="Email of the OIDC user to promote to admin on first login.",
        json_schema_extra={
            "server_only": True,
            "category": "Authentication",
            "depends_on": "oidc_issuer_url",
        },
    )

    @property
    def is_local(self) -> bool:
        return self.mode == "local"

    @property
    def redis_enabled(self) -> bool:
        """Redis backs the cache, sessions and the turn log when a URL is set."""
        return self.redis_url is not None

    @property
    def prefect_embedded(self) -> bool:
        """Prefect and the flows run inside this process, not in a server and worker."""
        return self.mode == "local"

    @property
    def backends_editable(self) -> bool:
        """The app may edit its own backends file, server mode leaves it to ops."""
        return self.mode == "local"

    @property
    def data_dir_confined(self) -> bool:
        """File paths must stay under `data_dir`, except in local mode."""
        return self.mode == "server"

    @property
    def resolved_agent_app_url(self) -> str | None:
        """The URL the agent reaches this app on, the CLI-pinned one locally."""
        if self.is_local:
            return os.environ.get(LOCAL_APP_URL_ENV)
        return self.agent_app_url

    @property
    def auth_enabled(self) -> bool:
        """Auth is on in server mode, off in local mode."""
        return self.mode == "server"

    @property
    def oidc_enabled(self) -> bool:
        """OIDC needs an issuer, client id and secret, mirroring agent_enabled."""
        return bool(
            self.oidc_issuer_url and self.oidc_client_id and self.oidc_client_secret
        )

    @property
    def vm(self) -> VmSettings:
        """The `VM_*` settings, read from the environment once at construction."""
        return self._vm

    @property
    def runs_enabled(self) -> bool:
        """Whether runs are on, decided once at construction (`decide_runs_enabled`)."""
        return self._runs_enabled

    @property
    def ratelimit_active(self) -> bool:
        """Rate limiting only applies in server mode."""
        return self.mode == "server" and self.ratelimit_enabled

    @property
    def cookie_secure(self) -> bool:
        """Secure cookies only in server mode served over https."""
        return self.mode == "server" and self.base_url.startswith("https")

    # Networks
    max_upload_size_mb: int = Field(
        default=2000,
        description="Maximum network file upload size in megabytes",
        json_schema_extra={"server_only": True, "category": "Networks"},
    )

    # Tasks
    prefect_api_url: str | None = Field(
        default=None,
        description=(
            "Prefect API URL the app submits background flows to "
            "(e.g. http://prefect-server:4200/api). Server mode only: "
            "local mode runs an ephemeral Prefect under data_dir and "
            "requires this unset."
        ),
        json_schema_extra={"server_only": True, "category": "Tasks"},
    )
    worker_concurrency: int = Field(
        default=2,
        ge=1,
        description=(
            "How many background task flows (imports, workflow clones) one "
            "serve loop executes at once. Plots are served synchronously, "
            "not queued as flows."
        ),
        json_schema_extra={"category": "Tasks"},
    )

    # Runs
    run_concurrency: int = Field(
        default=1,
        ge=1,
        description=(
            "How many workflow runs execute at once. Every run, local or "
            "HPC, only launches and polls a compute backend job, so a "
            "server worker can afford far more than one."
        ),
        json_schema_extra={"category": "Runs"},
    )
    run_sync_interval: float = Field(
        default=10.0,
        description=(
            "Interval in seconds between background run-reconciliation cycles "
            "(the crash net that catches a run whose flow never got to report "
            "its own terminal status)"
        ),
        json_schema_extra={"server_only": True, "category": "Runs"},
    )
    pixi_path: str = Field(
        default="pixi",
        description=(
            "Pixi executable the local compute backend uses to run snakemake "
            "in-process. A bare name is resolved via PATH; a full path "
            "bypasses PATH lookup."
        ),
        json_schema_extra={"category": "Runs"},
    )
    run_max_queue_age: int = Field(
        default=1800,
        description=(
            "Maximum seconds a run may stay QUEUED before the reconcile loop "
            "fails the run with a 'no worker' reason"
        ),
        json_schema_extra={"server_only": True, "category": "Runs"},
    )
    run_max_duration: int = Field(
        default=259200,
        description=(
            "Maximum seconds a run may stay RUNNING before the reconcile loop "
            "stops and fails the run"
        ),
        json_schema_extra={"server_only": True, "category": "Runs"},
    )
    run_vm_slots: int = Field(
        default=1,
        ge=1,
        description=(
            "Size of the 'run-vm-slots' Prefect global concurrency limit: how "
            "many run VMs may exist on the worker's host at once. Applies "
            "only to backends reporting the microvm runtime."
        ),
        json_schema_extra={"server_only": True, "category": "Runs"},
    )
    run_runtime: Literal["disabled", "unsafe-process", "microvm"] = Field(
        default="disabled",
        description=(
            "The confinement a run executes under on the worker: 'disabled' "
            "refuses to launch runs at all, 'unsafe-process' runs them "
            "unconfined on the worker's host, 'microvm' runs them in an "
            "ephemeral microVM. Local mode always resolves to "
            "'unsafe-process' (see resolved_run_runtime)."
        ),
        json_schema_extra={"server_only": True, "category": "Runs"},
    )

    @property
    def resolved_run_runtime(self) -> Literal["disabled", "unsafe-process", "microvm"]:
        """`run_runtime`, pinned to 'unsafe-process' in local mode."""
        if self.is_local:
            return "unsafe-process"
        return self.run_runtime

    callback_url_allowed_domains: str = Field(
        default="",
        description=(
            "Comma-separated list of allowed domains for run callback URLs "
            "(e.g. hooks.myorg.dev,example.com). "
            "Callbacks are rejected unless the host matches. "
            "Empty disables callbacks entirely."
        ),
        json_schema_extra={"server_only": True, "category": "Runs"},
    )

    @property
    def resolved_callback_domains(self) -> list[str]:
        """Parse CALLBACK_URL_ALLOWED_DOMAINS into a list of domain strings."""
        if not self.callback_url_allowed_domains:
            return []
        return [
            d.strip() for d in self.callback_url_allowed_domains.split(",") if d.strip()
        ]

    backends_file: str | None = Field(
        default=None,
        description=(
            "Path to a YAML file declaring compute backends. Defaults to "
            "backends.yaml under data_dir."
        ),
        json_schema_extra={"category": "Runs"},
    )

    @property
    def backends_file_path(self) -> Path:
        """The explicit backends_file value, or backends.yaml under data_dir."""
        if self.backends_file:
            return Path(self.backends_file)
        return self.data_dir_path / "backends.yaml"

    # Agent
    agent_service_url: str | None = Field(
        default=None,
        description=(
            "URL of the agent service (e.g. http://agent:8000). "
            "Unset disables the assistant."
        ),
        json_schema_extra={"server_only": True, "category": "Agent"},
    )
    agent_service_secret: str | None = Field(
        default=None,
        description=(
            "Shared secret signing scoped agent credentials, honored on the "
            "back-channel and on marked public routes."
        ),
        json_schema_extra={
            "server_only": True,
            "category": "Agent",
            "depends_on": "agent_service_url",
        },
    )
    agent_app_url: str | None = Field(
        default=None,
        description=(
            "URL the agent service uses to reach the app API. Required whenever "
            "AGENT_SERVICE_URL is set."
        ),
        json_schema_extra={
            "server_only": True,
            "category": "Agent",
            "depends_on": "agent_service_url",
        },
    )
    agent_llm_api_key: str | None = Field(
        default=None,
        description="API key for the LLM provider. Optional for local endpoints.",
        json_schema_extra={
            "server_only": True,
            "category": "Agent",
            "depends_on": "agent_service_url",
        },
    )
    agent_llm_base_url: str = Field(
        default="https://openrouter.ai/api/v1",
        description=(
            "OpenAI-compatible API base URL. OpenRouter by default, which "
            "reaches every provider through one key. "
            "OpenAI: https://api.openai.com/v1/. Ollama: http://localhost:11434/v1."
        ),
        json_schema_extra={
            "server_only": True,
            "category": "Agent",
            "depends_on": "agent_service_url",
        },
    )
    agent_turn_timeout: int = Field(
        default=600,
        description="Wall clock limit in seconds for one agent turn.",
        json_schema_extra={
            "server_only": True,
            "category": "Agent",
            "depends_on": "agent_service_url",
        },
    )
    agent_exec_runtime: Literal["microvm", "disabled", "unsafe-process"] = Field(
        default="disabled",
        description=(
            "Runtime the assistant's tool calls execute under. Must equal "
            "the agent service's own AGENT_EXEC_RUNTIME setting. "
            "unsafe-process runs model code unconfined on the host, keep "
            "off shared or public deployments; disabled refuses every tool "
            "call. While a run is live on the project, microvm mounts the "
            "workdir read-only; unsafe-process cannot (the shell is "
            "unconfined), so there only the file tools and routes refuse "
            "writes."
        ),
        json_schema_extra={
            "server_only": True,
            "category": "Agent",
            "depends_on": "agent_service_url",
        },
    )
    agent_exec_timeout: int = Field(
        default=120,
        description="Wall clock limit in seconds for one execution tool call.",
        json_schema_extra={
            "server_only": True,
            "category": "Agent",
            "depends_on": "agent_service_url",
        },
    )
    agent_exec_output_cap: int = Field(
        default=32768,
        description="Max bytes of combined stdout/stderr kept per execution call.",
        json_schema_extra={
            "server_only": True,
            "category": "Agent",
            "depends_on": "agent_service_url",
        },
    )
    agent_exec_python: str = Field(
        default="python3",
        description="Interpreter used for the run_python tool.",
        json_schema_extra={
            "server_only": True,
            "category": "Agent",
            "depends_on": "agent_service_url",
        },
    )
    agent_dryrun_timeout: int = Field(
        default=900,
        ge=1,
        description=(
            "Wall clock limit in seconds for one snakemake dry-run call (the "
            "diagnostician's, or the submission check before a bundle runs); "
            "the first on a fresh checkout also installs its pixi environment."
        ),
        json_schema_extra={
            "server_only": True,
            "category": "Agent",
            "depends_on": "agent_service_url",
        },
    )
    agent_session_file_max_bytes: int = Field(
        default=2 * 1024 * 1024,
        description=(
            "Max size of one file an agent writes into its session's files "
            "dir, the sources of a bundle's data changes."
        ),
        json_schema_extra={
            "server_only": True,
            "category": "Agent",
            "depends_on": "agent_service_url",
        },
    )
    report_run_timeout: int = Field(
        default=600,
        ge=1,
        description="Wall clock limit in seconds for one report cell run.",
        json_schema_extra={"category": "Agent"},
    )
    knowledge_repo_token: str | None = Field(
        default=None,
        description=(
            "GitHub token for cloning the private knowledge base repo. "
            "Unset relies on ambient git credentials."
        ),
        json_schema_extra={
            "server_only": True,
            "category": "Agent",
            "depends_on": "agent_service_url",
        },
    )

    @property
    def report_run_job_timeout(self) -> int:
        """The outer bound on one report run, past the driver's own timeout."""
        return self.report_run_timeout + 30

    @property
    def agent_enabled(self) -> bool:
        """Local always spawns an agent, server needs a service URL and a secret."""
        return self.is_local or bool(
            self.agent_service_url and self.agent_service_secret
        )

    @property
    def resolved_agent_exec_runtime(
        self,
    ) -> Literal["microvm", "disabled", "unsafe-process"]:
        """Local mode always runs unconfined; server mode honours the setting."""
        if self.is_local:
            return "unsafe-process"
        return self.agent_exec_runtime

    @property
    def agent_exec_active(self) -> bool:
        """Whether the assistant's tool-call exec is available at all."""
        return self.resolved_agent_exec_runtime != "disabled"

    # Redis
    redis_url: str | None = Field(
        default=None,
        description="Redis connection URL for caching (optional)",
        json_schema_extra={"server_only": True, "category": "Redis"},
    )
    plot_cache_ttl: int = Field(
        default=86400,
        description=(
            "Time-to-live in seconds for the plot registry's Redis cache "
            "entries, keyed by record, plot kind and params."
        ),
        json_schema_extra={
            "server_only": True,
            "category": "Redis",
            "depends_on": "redis_url",
        },
    )
    chart_cache_ttl: int = Field(
        default=86400,
        description=(
            "Time-to-live in seconds for the chart render Redis cache entries."
        ),
        json_schema_extra={
            "server_only": True,
            "category": "Redis",
            "depends_on": "redis_url",
        },
    )
    network_cache_ttl: int = Field(
        default=7200,
        description="Time-to-live in seconds for network cache entries",
        json_schema_extra={
            "server_only": True,
            "category": "Redis",
            "depends_on": "redis_url",
        },
    )

    # Rate limiting
    ratelimit_enabled: bool = Field(
        default=True,
        description="Enable per route rate limiting.",
        json_schema_extra={"server_only": True, "category": "Rate limiting"},
    )
    ratelimit_default: str = Field(
        default="120/minute",
        description="Default per key rate limit applied to all routes",
        json_schema_extra={"server_only": True, "category": "Rate limiting"},
    )
    ratelimit_login: str = Field(
        default="5/minute;20/hour",
        description="Rate limit for the auth routes (setup, register, login).",
        json_schema_extra={"server_only": True, "category": "Rate limiting"},
    )
    ratelimit_expensive: str = Field(
        default="60/minute;600/hour",
        description=(
            "Rate limit for the app's expensive synchronous routes "
            "(network export, statistics and chart renders)."
        ),
        json_schema_extra={"server_only": True, "category": "Rate limiting"},
    )
    trust_cloudflare_ip: bool = Field(
        default=False,
        description=(
            "Trust the CF-Connecting-IP header as the client IP for rate limiting. "
            "Only enable when the app sits behind a Cloudflare tunnel."
        ),
        json_schema_extra={"server_only": True, "category": "Rate limiting"},
    )

    # Email
    smtp_host: str | None = Field(
        default=None,
        description="SMTP server hostname (enables email notifications when set)",
        json_schema_extra={"server_only": True, "category": "Email"},
    )
    smtp_port: int = Field(
        default=587,
        description="SMTP server port",
        json_schema_extra={
            "server_only": True,
            "category": "Email",
            "depends_on": "smtp_host",
        },
    )
    smtp_username: str | None = Field(
        default=None,
        description="SMTP authentication username",
        json_schema_extra={
            "server_only": True,
            "category": "Email",
            "depends_on": "smtp_host",
        },
    )
    smtp_password: str | None = Field(
        default=None,
        description="SMTP authentication password",
        json_schema_extra={
            "server_only": True,
            "category": "Email",
            "depends_on": "smtp_host",
        },
    )
    smtp_use_tls: bool = Field(
        default=True,
        description="Use TLS/STARTTLS for SMTP connection",
        json_schema_extra={
            "server_only": True,
            "category": "Email",
            "depends_on": "smtp_host",
        },
    )
    smtp_from_address: str = Field(
        default="noreply@pypsa-app.local",
        description="Sender email address for notifications",
        json_schema_extra={
            "server_only": True,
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
        json_schema_extra={"server_only": True, "category": "Sharing"},
    )
    sharing_member_lookup_enabled: bool = Field(
        default=True,
        description=(
            "Allow substring matching when a project owner searches for a user "
            "to add as a member. Off restricts a search to an exact username or "
            "email match."
        ),
        json_schema_extra={"server_only": True, "category": "Sharing"},
    )

    @model_validator(mode="after")
    def build_vm(self) -> Self:
        # Runs first so a malformed VM_* config fails construction in every mode.
        self._vm = VmSettings()
        return self

    @model_validator(mode="after")
    def validate_knowledge_dir(self) -> Self:
        if self.knowledge_dir and not (self.knowledge_path / "topics").is_dir():
            msg = (
                f"KNOWLEDGE_DIR {self.knowledge_dir!r} has no topics/ directory, "
                "point it at the root of a knowledge checkout"
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def validate_mode_matrix(self) -> Self:
        # Must run before resolve_database_url, whose assignment would mark
        # database_url as user-set for every local-mode Settings() otherwise.
        if self.is_local:
            for field in SERVER_ONLY_FIELDS:
                if field in self.model_fields_set:
                    msg = f"{field.upper()} is a server-mode setting and MODE=local"
                    raise ValueError(msg)
            # VM_* lives on its own settings class (runner.settings.VmSettings),
            # not a Settings field, so the server-only matrix above can't see
            # it; reject any explicitly-set VM_* the same way.
            for name in self.vm.model_fields_set:
                msg = f"VM_{name.upper()} is a server-mode setting and MODE=local"
                raise ValueError(msg)
            return self

        # Server mode requires the full stack. Auth is always on and the first-run
        # setup page provisions the initial admin, so no auth method is set in env.
        # Microvm additionally requires VM_IMAGE and VM_PIXI_CACHE_DIR.
        if not self.database_url.startswith("postgresql"):
            msg = "DATABASE_URL must be a postgresql URL for MODE=server"
            raise ValueError(msg)
        if not self.redis_url:
            msg = "REDIS_URL is required for MODE=server"
            raise ValueError(msg)
        # Scoped to agent_service_url rather than agent_enabled. A server
        # without the assistant configured at all needs no app URL either.
        if self.agent_service_url and not self.agent_app_url:
            msg = "AGENT_APP_URL is required when AGENT_SERVICE_URL is set"
            raise ValueError(msg)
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
    def validate_microvm_run_runtime(self) -> Self:
        # Mirrors RunnerConfig's own microvm requirement (runner/config.py),
        # so a bad VM_* config fails at boot instead of on the worker's first
        # flow run. VmSettings' own absolute-path validator already covers a
        # relative VM_PIXI_CACHE_DIR/VM_DOWNLOAD_CACHE_DIR.
        if self.run_runtime == "microvm":
            vm = self.vm
            if vm.image is None:
                msg = "VM_IMAGE is required when RUN_RUNTIME is 'microvm'"
                raise ValueError(msg)
            if vm.pixi_cache_dir is None:
                msg = "VM_PIXI_CACHE_DIR is required when RUN_RUNTIME is 'microvm'"
                raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def resolve_database_url(self) -> Self:
        if self.database_url == DERIVED_DATABASE_URL:
            self.database_url = f"sqlite:///{self.data_dir_path}/pypsa-app.db"
            # A derived value is never an explicit field.
            self.__pydantic_fields_set__.discard("database_url")
        return self

    @model_validator(mode="after")
    def decide_runs_enabled(self) -> Self:
        """Local mode always runs, server needs a run runtime or a backends file.

        Only existence is checked, so `Settings` stays free of the `services` layer.
        """
        self._runs_enabled = self.is_local or (
            self.run_runtime != "disabled" or self.backends_file_path.exists()
        )
        return self

    @model_validator(mode="after")
    def validate_default_workflow(self) -> Self:
        # is_http_git_url (utils.validation) imports settings at module scope,
        # so calling it here would circular-import during construction.
        # Inlined with urllib.parse instead.
        if get_profile(self.default_workflow) is not None:
            return self
        parsed = urllib.parse.urlparse(self.default_workflow)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return self
        msg = (
            f"DEFAULT_WORKFLOW {self.default_workflow!r} is neither a known "
            "catalog model id nor an http(s) git URL"
        )
        raise ValueError(msg)

    @model_validator(mode="after")
    def mint_local_agent_secret(self) -> Self:
        # Server-only, so an override copy must not carry the minted secret.
        if self.is_local and not self.agent_service_secret:
            self.agent_service_secret = secrets.token_urlsafe(32)
            self.__pydantic_fields_set__.discard("agent_service_secret")
        return self


# Field names that only make sense in server mode, collected from each field's
# json_schema_extra "server_only" marker. Setting any of them under MODE=local
# is rejected. Agent LLM fields stay env-settable in server mode only, in local
# mode they live in the runtime store.
SERVER_ONLY_FIELDS: frozenset[str] = frozenset(
    name
    for name, field in Settings.model_fields.items()
    if isinstance(field.json_schema_extra, dict)
    and field.json_schema_extra.get("server_only")
)


_installed: Settings | None = None


def current() -> Settings:
    """The installed settings, built from the environment on first use."""
    global _installed  # noqa: PLW0603
    if _installed is None:
        _installed = Settings()
    return _installed


def install(instance: Settings) -> None:
    """Make this instance the process-wide settings."""
    global _installed  # noqa: PLW0603
    _installed = instance


class _SettingsProxy:
    """Forwards attribute access to the installed settings."""

    __slots__ = ()

    def __getattr__(self, name: str) -> Any:
        return getattr(current(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(current(), name, value)

    def __delattr__(self, name: str) -> None:
        delattr(current(), name)


settings = cast("Settings", _SettingsProxy())
