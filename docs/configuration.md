# Configuration Reference

Environment variables for PyPSA App.

## Application

| Variable | Description | Default |
|----------|-------------|---------|
| `MODE` | Deployment mode. local is single-user on SQLite, server is multi-user on PostgreSQL. | `local` |
| `BASE_URL` | Publicly accessible URL of the application | `http://localhost:5173` |
| `DEMO_MODE` | Public read-only demo deployment. Disables all write endpoints, uses a shared 'demo' user. Requires AUTH_ENABLED. | `false` |
| `DEMO_USERNAME` | Username of the shared demo account. | `demo` |
| `DEMO_PASSWORD` | Password of the shared demo account. | `demopypsa` |
| `DATA_DIR` | File storage directory to store application data and network files | - |
| `PROJECTS_ROOT` | Root directory for project workdirs. Defaults to a directory inside data_dir. | - |
| `CORS_ORIGINS` | Comma-separated list of allowed CORS origins for the separate frontend | `http://localhost:5173,http://localhost:5174` |

## Database

| Variable | Description | Default |
|----------|-------------|---------|
| `DATABASE_URL` | Database URL (SQLite and PostgreSQL are supported). Defaults to a SQLite file inside data_dir. | `__derive_from_data_dir__` |

## Authentication

| Variable | Description | Default |
|----------|-------------|---------|
| `SESSION_TTL` | Session time-to-live in seconds (default: 7 days) | `604800` |
| `AUTH_REGISTRATION_ENABLED` | Allow self-service account registration in server mode. | `false` |

## Networks

| Variable | Description | Default |
|----------|-------------|---------|
| `MAX_UPLOAD_SIZE_MB` | Maximum network file upload size in megabytes | `2000` |

## Tasks

| Variable | Description | Default |
|----------|-------------|---------|
| `PREFECT_API_URL` | Prefect API URL the app submits background flows to (e.g. http://prefect-server:4200/api). Server mode only: local mode runs an ephemeral Prefect under data_dir and requires this unset. | - |

## Runs

| Variable | Description | Default |
|----------|-------------|---------|
| `RUN_SYNC_INTERVAL` | Interval in seconds between background run-reconciliation cycles (the crash net that catches a run whose flow never got to report its own terminal status) | `10.0` |
| `PIXI_PATH` | Pixi executable a local-mode run uses to execute snakemake. A bare name is resolved via PATH; a full path bypasses PATH lookup. | `pixi` |
| `CALLBACK_URL_ALLOWED_DOMAINS` | Comma-separated list of allowed domains for run callback URLs (e.g. hooks.myorg.dev,example.com). Callbacks are rejected unless the host matches. Empty disables callbacks entirely. | `` |
| `SNAKEDISPATCH_BACKENDS` | Comma-separated list of Snakedispatch backends in name=url format (e.g. cluster-a=http://sd-a:8000,cluster-b=http://sd-b:8000) | - |

## Runs/Snakedispatch

| Variable | Description | Default |
|----------|-------------|---------|
| `WORKFLOW_DEFAULT_CONFIG` | Workflow-relative path of the stock default config used for semantic config diffs. | `config/config.default.yaml` |

## Agent

| Variable | Description | Default |
|----------|-------------|---------|
| `AGENT_SERVICE_URL` | URL of the agent service (e.g. http://agent:8000). Unset disables the assistant. | - |
| `AGENT_SERVICE_SECRET` | Shared secret signing turn tokens for the agent back-channel. | - |
| `AGENT_APP_URL` | URL the agent service uses to reach the app API. Falls back to base_url. | - |
| `AGENT_LLM_MODELS` | Comma-separated model names users may pick for the assistant. The first entry is the default. Planned to become an admin setting. | `claude-sonnet-4-5` |
| `AGENT_LLM_API_KEY` | API key for the LLM provider. Optional for local endpoints. | - |
| `AGENT_LLM_BASE_URL` | OpenAI-compatible API base URL. Anthropic by default. OpenAI: https://api.openai.com/v1/. Ollama: http://localhost:11434/v1. | `https://api.anthropic.com/v1/` |
| `AGENT_TURN_TIMEOUT` | Wall clock limit in seconds for one agent turn. | `600` |
| `AGENT_EXEC_ENABLED` | Enable agent code execution tools (unsandboxed, keep off on multi-user deployments). Unset defaults on in local mode, off in server mode. | - |
| `AGENT_EXEC_TIMEOUT` | Wall clock limit in seconds for one execution tool call. | `120` |
| `AGENT_EXEC_OUTPUT_CAP` | Max bytes of combined stdout/stderr kept per execution call. | `32768` |
| `AGENT_EXEC_PYTHON` | Interpreter used for the run_python tool. | `python3` |
| `AGENT_DEFAULT_WORKFLOW_REPO` | Default workflow repo the agent checks out for a new workdir. | `https://github.com/PyPSA/pypsa-eur` |

## Redis

| Variable | Description | Default |
|----------|-------------|---------|
| `REDIS_URL` | Redis connection URL for caching (optional) | - |
| `PLOT_CACHE_TTL` | Time-to-live in seconds for plot cache entries | `86400` |
| `NETWORK_CACHE_TTL` | Time-to-live in seconds for network cache entries | `7200` |
| `MAX_CACHE_SIZE_MB` | Maximum cache size in megabytes | `50` |

## Rate limiting

| Variable | Description | Default |
|----------|-------------|---------|
| `RATELIMIT_ENABLED` | Enable per route rate limiting. | `true` |
| `RATELIMIT_DEFAULT` | Default per key rate limit applied to all routes | `120/minute` |
| `RATELIMIT_LOGIN` | Rate limit for the auth routes (setup, register, login). | `5/minute;20/hour` |
| `RATELIMIT_EXPENSIVE` | Rate limit for task queueing routes (plots, statistics). | `60/minute;600/hour` |
| `TRUST_CLOUDFLARE_IP` | Trust the CF-Connecting-IP header as the client IP for rate limiting. Only enable when the app sits behind a Cloudflare tunnel. | `false` |

## Email

| Variable | Description | Default |
|----------|-------------|---------|
| `SMTP_HOST` | SMTP server hostname (enables email notifications when set) | - |
| `SMTP_PORT` | SMTP server port | `587` |
| `SMTP_USERNAME` | SMTP authentication username | - |
| `SMTP_PASSWORD` | SMTP authentication password | - |
| `SMTP_USE_TLS` | Use TLS/STARTTLS for SMTP connection | `true` |
| `SMTP_FROM_ADDRESS` | Sender email address for notifications | `noreply@pypsa-app.local` |
