"""Application configuration using environment variables"""

import logging
import urllib.parse
from pathlib import Path, PurePosixPath
from typing import Literal, Self

from platformdirs import user_data_dir
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from pypsa_app.backend.workflow_catalog import get_entry

logger = logging.getLogger(__name__)

# The assistant's knowledge base, the zygon-knowledge submodule shipped as
# package data. Tests point at a fixture tree by monkeypatching this constant.
KNOWLEDGE_ROOT = Path(__file__).resolve().parents[1] / "knowledge"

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
            "Workflow the agent clones when a project has none: a catalog "
            "model id or an http(s) git URL."
        ),
        json_schema_extra={"category": "Application"},
    )
    default_workflow_ref: str | None = Field(
        default=None,
        description=(
            "Ref used only when default_workflow is a raw URL; a catalog id "
            "always uses the catalog's pinned ref."
        ),
        json_schema_extra={"category": "Application"},
    )
    pypsa_eur_workflow_token: str | None = Field(
        default=None,
        description=(
            "Read token for the pypsa-eur catalog repo only, never sent to "
            "any other repo."
        ),
        json_schema_extra={"category": "Application"},
    )

    @property
    def data_dir_path(self) -> Path:
        """Computed absolute path to data directory"""
        return Path(self.data_dir).resolve()

    @property
    def networks_path(self) -> Path:
        """Computed path to networks directory"""
        return self.data_dir_path / "networks"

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
    def runs_enabled(self) -> bool:
        """Local mode always runs on the vendored deps, server needs a backend.

        Server mode counts either a configured `run_runtime` (the worker
        executes runs directly on its own host, no backends file needed) or
        a backends file's mere existence, not a full parse, so `Settings`
        stays free of the `services` layer (`load_backends_file` lives there
        and does the real parse and validation). This only gates router
        mounting and the boot-time checks below it, both of which tolerate a
        backends file that declares zero live backends.
        """
        if self.is_local:
            return True
        return self.run_runtime != "disabled" or self.backends_file_path.exists()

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
            "The sandbox a run executes under on the worker: 'disabled' "
            "refuses to launch runs at all, 'unsafe-process' runs them "
            "unsandboxed on the worker's host, 'microvm' runs them in an "
            "ephemeral microVM. Local mode always resolves to "
            "'unsafe-process' (see resolved_run_runtime)."
        ),
        json_schema_extra={"server_only": True, "category": "Runs"},
    )
    run_vm_image: str | None = Field(
        default=None,
        description=(
            "Run VM guest image, a tarball path or a registry reference. "
            "Required when run_runtime is 'microvm'."
        ),
        json_schema_extra={"server_only": True, "category": "Runs"},
    )
    run_vm_cpus: int | None = Field(
        default=None,
        ge=1,
        description=(
            "vCPUs for a run VM. Unset resolves to the worker host's core "
            "count minus one."
        ),
        json_schema_extra={"server_only": True, "category": "Runs"},
    )
    run_vm_memory_mib: int | None = Field(
        default=None,
        ge=1024,
        description=(
            "Memory in MiB for a run VM. Unset resolves to the worker "
            "host's memory minus headroom for run_vm_slots concurrent VMs."
        ),
        json_schema_extra={"server_only": True, "category": "Runs"},
    )
    run_vm_rootfs_mib: int = Field(
        default=8192,
        description="Root filesystem size in MiB for a run VM's guest disk.",
        json_schema_extra={"server_only": True, "category": "Runs"},
    )
    run_workdir_quota_mib: int = Field(
        default=204800,
        description="Quota in MiB for a run VM's workdir bind mount.",
        json_schema_extra={"server_only": True, "category": "Runs"},
    )
    run_cache_quota_mib: int = Field(
        default=512000,
        description="Quota in MiB for a run VM's shared cache bind mount.",
        json_schema_extra={"server_only": True, "category": "Runs"},
    )
    run_pixi_cache_dir: str | None = Field(
        default=None,
        description=(
            "Absolute path to the pixi package cache shared across run VMs. "
            "Required when run_runtime is 'microvm'."
        ),
        json_schema_extra={"server_only": True, "category": "Runs"},
    )
    run_download_cache_dir: str | None = Field(
        default=None,
        description=(
            "Absolute path to Snakemake's shared download cache, mounted "
            "into each run VM."
        ),
        json_schema_extra={"server_only": True, "category": "Runs"},
    )
    run_vm_env: dict[str, str] = Field(
        default={},
        description=(
            "Extra environment variables for every run VM, as a JSON object, "
            "e.g. a solver license path. Never overrides the guest's own keys."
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
    workflow_default_config: str = Field(
        default="config/config.default.yaml",
        description=(
            "Workflow-relative path of the stock default config used for "
            "semantic config diffs."
        ),
        json_schema_extra={"server_only": True, "category": "Runs"},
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
        description="Shared secret signing turn tokens for the agent back-channel.",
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
            "unsafe-process runs model code unsandboxed on the host, keep "
            "off shared or public deployments; disabled refuses every tool "
            "call."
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
        default=300,
        ge=1,
        description="Wall clock limit in seconds for one snakemake dry-run call.",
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
    def agent_enabled(self) -> bool:
        """The assistant needs both a service to call and a secret to sign with."""
        return bool(self.agent_service_url and self.agent_service_secret)

    @property
    def resolved_agent_exec_runtime(
        self,
    ) -> Literal["microvm", "disabled", "unsafe-process"]:
        """Local mode always runs unsandboxed; server mode honours the setting."""
        if self.is_local:
            return "unsafe-process"
        return self.agent_exec_runtime

    @property
    def agent_exec_active(self) -> bool:
        """Whether the assistant's tool-call exec is available at all."""
        return self.resolved_agent_exec_runtime != "disabled"

    # Caching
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
            "(network export, plot render and batch)."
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

    # SMTP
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

    cors_origins: str = Field(
        default="http://localhost:5173,http://localhost:5174",
        description=(
            "Comma-separated list of allowed CORS origins for the separate frontend"
        ),
        json_schema_extra={"server_only": True, "category": "Application"},
    )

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
    def validate_mode_matrix(self) -> Self:
        # Must run before resolve_database_url, whose assignment would mark
        # database_url as user-set for every local-mode Settings() otherwise.
        if self.is_local:
            for field in SERVER_ONLY_FIELDS:
                if field in self.model_fields_set:
                    msg = f"{field.upper()} is a server-mode setting and MODE=local"
                    raise ValueError(msg)
            return self

        # Server mode requires the full stack. Auth is always on and the first-run
        # setup page provisions the initial admin, so no auth method is set in env.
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
        # Mirrors RunnerConfig's own per-field microvm validators
        # (runner/config.py), so a bad RUN_* config fails at boot
        # instead of on the worker's first flow run.
        if self.run_runtime == "microvm":
            if self.run_vm_image is None:
                msg = "RUN_VM_IMAGE is required when RUN_RUNTIME is 'microvm'"
                raise ValueError(msg)
            if self.run_pixi_cache_dir is None:
                msg = "RUN_PIXI_CACHE_DIR is required when RUN_RUNTIME is 'microvm'"
                raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def validate_run_cache_dirs_are_absolute(self) -> Self:
        # Mirrors RunnerConfig's own `_require_absolute_paths`
        # (runner/config.py: pixi_cache_dir, download_cache_dir), so a
        # relative RUN_PIXI_CACHE_DIR/RUN_DOWNLOAD_CACHE_DIR fails at boot
        # instead of as a raw pydantic ValidationError on the worker's first
        # flow run.
        for field in ("run_pixi_cache_dir", "run_download_cache_dir"):
            value = getattr(self, field)
            if value is not None and not PurePosixPath(value).is_absolute():
                msg = f"{field.upper()} must be an absolute path"
                raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def resolve_database_url(self) -> Self:
        if self.database_url == DERIVED_DATABASE_URL:
            self.database_url = f"sqlite:///{self.data_dir_path}/pypsa-app.db"
        return self

    @model_validator(mode="after")
    def validate_default_workflow(self) -> Self:
        # is_http_git_url (utils.validation) imports settings at module scope,
        # so calling it here would circular-import during construction.
        # Inlined with urllib.parse instead.
        if get_entry(self.default_workflow) is not None:
            return self
        parsed = urllib.parse.urlparse(self.default_workflow)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return self
        msg = (
            f"DEFAULT_WORKFLOW {self.default_workflow!r} is neither a known "
            "catalog model id nor an http(s) git URL"
        )
        raise ValueError(msg)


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


settings = Settings()
