# Configuration Reference

Environment variables for PyPSA App.

The Mode column reads `both` or `server` for the app's own settings (read from the app's own env file); `agent` marks a variable read by the separate agent service (`AGENT_` prefix) and `snakedispatch` one read by the separate launcher process (`SNAKEDISPATCH_` prefix) — neither is set through the app's env file.

## Application

| Variable | Description | Default | Mode |
|----------|-------------|---------|------|
| `MODE` | Deployment mode. local is single-user on SQLite, server is multi-user on PostgreSQL. | `local` | both |
| `BASE_URL` | Publicly accessible URL of the application | `http://localhost:5173` | server |
| `DATA_DIR` | File storage directory to store application data and network files | - | both |
| `PROJECTS_ROOT` | Root directory for project workdirs. Defaults to a directory inside data_dir. | - | server |
| `KNOWLEDGE_DIR` | Directory to read the assistant's knowledge base from instead of the bundled tree, e.g. a local zygon-knowledge checkout. Read in place, cards are re-read on every call. | - | both |
| `MAP_STYLE_URL` | MapLibre style URL used for the map lens in light mode | `https://tiles.openfreemap.org/styles/positron` | both |
| `MAP_STYLE_URL_DARK` | MapLibre style URL used for the map lens in dark mode | `https://tiles.openfreemap.org/styles/dark` | both |
| `DEFAULT_WORKFLOW_REPO` | Default workflow repo checked out for a new project workspace. | `https://github.com/lkslab/pypsa-eur` | both |
| `DEFAULT_WORKFLOW_REF` | Ref cloned when a workspace falls back to the default repo. Bump together with the workflows/pypsa-eur submodule. | `ae6d6612e39a1ccb06f431e404b937183fd12725` | both |
| `WORKFLOW_REPO_TOKEN` | Read token for the default workflow repo only, never sent to any other repo. | - | both |
| `CORS_ORIGINS` | Comma-separated list of allowed CORS origins for the separate frontend | `http://localhost:5173,http://localhost:5174` | server |

## Observability

| Variable | Description | Default | Mode |
|----------|-------------|---------|------|
| `LOG_FORMAT` | Log line format. Defaults to json in server mode, text in local mode. | - | both |
| `SENTRY_DSN` | Sentry DSN. Unset disables error tracking entirely. | - | server |
| `SENTRY_ENVIRONMENT` | Sentry environment tag. | `production` | server |

## Database

| Variable | Description | Default | Mode |
|----------|-------------|---------|------|
| `DATABASE_URL` | Database URL (SQLite and PostgreSQL are supported). Defaults to a SQLite file inside data_dir. | - | server |
| `DB_RESET_ON_DRIFT` | On boot, drop and recreate the schema instead of refusing when the database is stamped with an unknown revision. For disposable greenfield stacks (dev.pypsa.org) only, never production data. | `false` | server |

## Authentication

| Variable | Description | Default | Mode |
|----------|-------------|---------|------|
| `SESSION_TTL` | Session time-to-live in seconds (default: 7 days) | `604800` | server |
| `AUTH_REGISTRATION_ENABLED` | Allow self-service account registration in server mode. | `false` | server |
| `AUTH_REGISTRATION_APPROVAL` | Require admin approval before a self-registered account can sign in. Off activates new accounts immediately. | `true` | server |
| `OIDC_ISSUER_URL` | OIDC provider issuer URL (e.g. https://accounts.example.com). Enables SSO login when set together with the client id and secret. | - | server |
| `OIDC_CLIENT_ID` | OIDC client id registered with the provider. | - | server |
| `OIDC_CLIENT_SECRET` | OIDC client secret registered with the provider. | - | server |
| `OIDC_PROVIDER_NAME` | Label shown on the SSO login button. | `SSO` | server |
| `OIDC_JIT_ENABLED` | Provision a new user on first OIDC login. Off requires a user with a matching federated identity to already exist. | `true` | server |
| `OIDC_ONLY` | Disable password login, keeping the runtime-settings escape hatch to turn it back on. | `false` | server |
| `OIDC_INITIAL_ADMIN` | Email of the OIDC user to promote to admin on first login. | - | server |

## Networks

| Variable | Description | Default | Mode |
|----------|-------------|---------|------|
| `MAX_UPLOAD_SIZE_MB` | Maximum network file upload size in megabytes | `2000` | server |

## Tasks

| Variable | Description | Default | Mode |
|----------|-------------|---------|------|
| `PREFECT_API_URL` | Prefect API URL the app submits background flows to (e.g. http://prefect-server:4200/api). Server mode only: local mode runs an ephemeral Prefect under data_dir and requires this unset. | - | server |
| `WORKER_CONCURRENCY` | How many background task flows (imports, plots, statistics, workspace setup) one serve loop executes at once. | `2` | both |

## Runs

| Variable | Description | Default | Mode |
|----------|-------------|---------|------|
| `RUN_CONCURRENCY` | How many workflow runs execute at once. Every run, local or HPC, only launches and polls a compute backend job, so a server worker can afford far more than one. | `1` | both |
| `RUN_SYNC_INTERVAL` | Interval in seconds between background run-reconciliation cycles (the crash net that catches a run whose flow never got to report its own terminal status) | `10.0` | server |
| `PIXI_PATH` | Pixi executable the local compute backend uses to run snakemake in-process. A bare name is resolved via PATH; a full path bypasses PATH lookup. | `pixi` | both |
| `RUN_MAX_QUEUE_AGE` | Maximum seconds a run may stay QUEUED before the reconcile loop fails the run with a 'no worker' reason | `1800` | server |
| `RUN_MAX_DURATION` | Maximum seconds a run may stay RUNNING before the reconcile loop stops and fails the run | `259200` | server |
| `RUN_VM_SLOTS` | Size of the 'run-vm-slots' Prefect global concurrency limit: how many run VMs may exist on the launcher's host at once. Applies only to backends reporting the microvm runtime. | `1` | server |
| `RUN_VM_PER_PROJECT` | Size of each project's 'run-vm-project-<id>' Prefect global concurrency limit: how many run VMs one project may hold at once. Applies only to backends reporting the microvm runtime. | `1` | server |
| `CALLBACK_URL_ALLOWED_DOMAINS` | Comma-separated list of allowed domains for run callback URLs (e.g. hooks.myorg.dev,example.com). Callbacks are rejected unless the host matches. Empty disables callbacks entirely. | `` | server |
| `SNAKEDISPATCH_BACKENDS` | Comma-separated list of Snakedispatch backends in name=url format (e.g. cluster-a=http://sd-a:8000,cluster-b=http://sd-b:8000) | - | server |

## Runs/Snakedispatch

| Variable | Description | Default | Mode |
|----------|-------------|---------|------|
| `WORKFLOW_DEFAULT_CONFIG` | Workflow-relative path of the stock default config used for semantic config diffs. | `config/config.default.yaml` | server |

## Agent

| Variable | Description | Default | Mode |
|----------|-------------|---------|------|
| `AGENT_SERVICE_URL` | URL of the agent service (e.g. http://agent:8000). Unset disables the assistant. | - | server |
| `AGENT_SERVICE_SECRET` | Shared secret signing turn tokens for the agent back-channel. | - | server |
| `AGENT_APP_URL` | URL the agent service uses to reach the app API. Falls back to base_url. | - | server |
| `AGENT_LLM_MODELS` | Comma-separated model names users may pick for the assistant. The first entry is the default. Left unset (or blank) with a non-default AGENT_LLM_BASE_URL, the list is discovered from the provider's /models endpoint instead. Planned to become an admin setting. | `z-ai/glm-5.3-flash` | server |
| `AGENT_LLM_API_KEY` | API key for the LLM provider. Optional for local endpoints. | - | server |
| `AGENT_LLM_BASE_URL` | OpenAI-compatible API base URL. OpenRouter by default, which reaches every provider through one key. OpenAI: https://api.openai.com/v1/. Ollama: http://localhost:11434/v1. A non-default value with no configured model list makes the assistant discover its models from this endpoint's /models. | `https://openrouter.ai/api/v1` | server |
| `AGENT_TURN_TIMEOUT` | Wall clock limit in seconds for one agent turn. | `600` | server |
| `AGENT_EXEC_RUNTIME` | Runtime the assistant's tool calls execute under. Must equal the agent service's own AGENT_EXEC_RUNTIME setting. unsafe-process runs model code unsandboxed on the host, keep off shared or public deployments; disabled refuses every tool call. | `disabled` | server |
| `AGENT_EXEC_TIMEOUT` | Wall clock limit in seconds for one execution tool call. | `120` | server |
| `AGENT_EXEC_OUTPUT_CAP` | Max bytes of combined stdout/stderr kept per execution call. | `32768` | server |
| `AGENT_EXEC_PYTHON` | Interpreter used for the run_python tool. | `python3` | server |
| `AGENT_DRYRUN_TIMEOUT` | Wall clock limit in seconds for one snakemake dry-run call. | `300` | server |
| `AGENT_SESSION_FILE_MAX_BYTES` | Max size of one file an agent writes into its session's files dir, the sources of a bundle's data changes. | `2097152` | server |
| `KNOWLEDGE_REPO_TOKEN` | GitHub token for cloning the private knowledge base repo. Unset relies on ambient git credentials. | - | server |
| `AGENT_DEFAULT_WORKFLOW_REPO` | Default workflow repo the agent checks out for a new workdir. | `https://github.com/PyPSA/pypsa-eur` | server |

## Redis

| Variable | Description | Default | Mode |
|----------|-------------|---------|------|
| `REDIS_URL` | Redis connection URL for caching (optional) | - | server |
| `PLOT_CACHE_TTL` | Time-to-live in seconds for plot cache entries | `86400` | server |
| `NETWORK_CACHE_TTL` | Time-to-live in seconds for network cache entries | `7200` | server |
| `MAX_CACHE_SIZE_MB` | Maximum cache size in megabytes | `50` | server |

## Rate limiting

| Variable | Description | Default | Mode |
|----------|-------------|---------|------|
| `RATELIMIT_ENABLED` | Enable per route rate limiting. | `true` | server |
| `RATELIMIT_DEFAULT` | Default per key rate limit applied to all routes | `120/minute` | server |
| `RATELIMIT_LOGIN` | Rate limit for the auth routes (setup, register, login). | `5/minute;20/hour` | server |
| `RATELIMIT_EXPENSIVE` | Rate limit for task queueing routes (plots, statistics). | `60/minute;600/hour` | server |
| `TRUST_CLOUDFLARE_IP` | Trust the CF-Connecting-IP header as the client IP for rate limiting. Only enable when the app sits behind a Cloudflare tunnel. | `false` | server |

## Email

| Variable | Description | Default | Mode |
|----------|-------------|---------|------|
| `SMTP_HOST` | SMTP server hostname (enables email notifications when set) | - | server |
| `SMTP_PORT` | SMTP server port | `587` | server |
| `SMTP_USERNAME` | SMTP authentication username | - | server |
| `SMTP_PASSWORD` | SMTP authentication password | - | server |
| `SMTP_USE_TLS` | Use TLS/STARTTLS for SMTP connection | `true` | server |
| `SMTP_FROM_ADDRESS` | Sender email address for notifications | `noreply@pypsa-app.local` | server |

## Sharing

| Variable | Description | Default | Mode |
|----------|-------------|---------|------|
| `SHARING_INSTANCE_VISIBLE_ENABLED` | Allow a project owner to mark their project instance-wide visible, granting every active user an implicit viewer role on it. Off refuses the flag everywhere: no implicit viewer, no listing, and responses report it false even where the row still carries it. | `true` | server |
| `SHARING_MEMBER_LOOKUP_ENABLED` | Allow substring matching when a project owner searches for a user to add as a member. Off restricts a search to an exact username or email match. | `true` | server |

## Agent service

| Variable | Description | Default | Mode |
|----------|-------------|---------|------|
| `AGENT_SANDBOX_IMAGE` | Registry reference or saved tarball of the tool-call sandbox image. Required when exec_runtime is microvm. | - | agent |
| `AGENT_SANDBOX_CPUS` | vCPUs allotted to each tool-call sandbox. | `2` | agent |
| `AGENT_SANDBOX_MEMORY_MIB` | Memory in MiB allotted to each tool-call sandbox. | `4096` | agent |
| `AGENT_SANDBOX_ROOTFS_MIB` | Root filesystem size in MiB for each tool-call sandbox. | `2048` | agent |
| `AGENT_SANDBOX_WORKDIR_QUOTA_MIB` | Quota in MiB for the project workdir mounted into each sandbox. | `204800` | agent |
| `AGENT_SANDBOX_MAX_VMS` | Global cap on concurrently running tool-call sandboxes. | `4` | agent |
| `AGENT_SANDBOX_MAX_VMS_PER_USER` | Per-user cap on concurrently running tool-call sandboxes. | `2` | agent |
| `AGENT_SANDBOX_ADMISSION_WAIT` | Seconds a tool call waits for a free sandbox admission slot before failing. | `30.0` | agent |
| `AGENT_RUNNER_IMAGE` | Registry reference or saved tarball of the dry-run runner image. Required when exec_runtime is microvm. | - | agent |
| `AGENT_PIXI_CACHE_DIR` | Absolute path to the pixi package cache shared across dry-run sandboxes. Required when exec_runtime is microvm. | - | agent |
| `AGENT_DOWNLOAD_CACHE_DIR` | Absolute path to Snakemake's shared download cache, mounted into each dry-run sandbox. | - | agent |
| `AGENT_OUTPUT_CACHE_DIR` | Absolute path to Snakemake's shared between-workflow output cache, mounted read-only into each dry-run sandbox so a cacheable rule's output (symlinked into the cache by a prior run) resolves instead of dangling. | - | agent |
| `AGENT_DRYRUN_CPUS` | vCPUs allotted to each dry-run sandbox. | `2` | agent |
| `AGENT_DRYRUN_MEMORY_MIB` | Memory in MiB allotted to each dry-run sandbox. | `4096` | agent |
| `AGENT_DRYRUN_ROOTFS_MIB` | Root filesystem size in MiB for each dry-run sandbox. | `2048` | agent |
| `AGENT_CACHE_QUOTA_MIB` | Quota in MiB for a dry-run sandbox's cache bind mounts. | `512000` | agent |

## Snakedispatch launcher

| Variable | Description | Default | Mode |
|----------|-------------|---------|------|
| `SNAKEDISPATCH_TRANSPORT` | Where a run's commands actually execute: 'process' runs them as a subprocess of this launcher, 'ssh' runs them on a remote HPC head node over SSH (see `ssh`). | `process` | snakedispatch |
| `SNAKEDISPATCH_LOCAL_RUNTIME` | The sandbox a 'process'-transport run executes under: 'disabled' refuses to launch runs at all, 'unsafe-process' runs them unsandboxed on this machine, 'microvm' (not yet available) would run them in an ephemeral microVM. Ignored when transport is 'ssh', where it must stay 'disabled'. | `disabled` | snakedispatch |
| `SNAKEDISPATCH_PIXI_PATH` | Path to the `pixi` binary. | `pixi` | snakedispatch |
| `SNAKEDISPATCH_DEFAULT_SNAKEMAKE_ARGS` | Snakemake CLI args prepended to every run's own args. | `[]` | snakedispatch |
| `SNAKEDISPATCH_LAUNCH_TIMEOUT` | Seconds to wait for a launched run's pid file to appear. | `10.0` | snakedispatch |
| `SNAKEDISPATCH_CACHE_DIR` | Absolute path to Snakemake's shared output cache and local storage prefix. Unset disables the shared cache. | - | snakedispatch |
| `SNAKEDISPATCH_IMAGE` | Run VM guest image, a tarball path or a registry reference. Required when local_runtime is 'microvm'. | - | snakedispatch |
| `SNAKEDISPATCH_VM_CPUS` | vCPUs for a run VM. Unset resolves to the host's core count minus one (see resolved_vm_cpus). | - | snakedispatch |
| `SNAKEDISPATCH_VM_MEMORY_MIB` | Memory in MiB for a run VM. Unset resolves to the host's memory minus headroom for max_vms concurrent VMs (see resolved_vm_memory_mib). | - | snakedispatch |
| `SNAKEDISPATCH_VM_ROOTFS_MIB` | Root filesystem size in MiB for a run VM's guest disk. | `8192` | snakedispatch |
| `SNAKEDISPATCH_WORKDIR_QUOTA_MIB` | Quota in MiB for a run VM's workdir bind mount. | `204800` | snakedispatch |
| `SNAKEDISPATCH_CACHE_QUOTA_MIB` | Quota in MiB for a run VM's shared cache bind mount. | `512000` | snakedispatch |
| `SNAKEDISPATCH_MAX_VMS` | Maximum number of run VMs this launcher may hold open at once. | `1` | snakedispatch |
| `SNAKEDISPATCH_PIXI_CACHE_DIR` | Absolute path to the pixi package cache shared across run VMs. Required when local_runtime is 'microvm'. | - | snakedispatch |
| `SNAKEDISPATCH_DOWNLOAD_CACHE_DIR` | Absolute path to Snakemake's shared download cache, mounted into each run VM. | - | snakedispatch |
| `SNAKEDISPATCH_SSH__HOST` | Hostname or IP of the HPC head node. | - | snakedispatch |
| `SNAKEDISPATCH_SSH__USER` | SSH username on the HPC head node. | - | snakedispatch |
| `SNAKEDISPATCH_SSH__KEY_PATH` | Path to the SSH private key. | `~/.ssh/id_rsa` | snakedispatch |
| `SNAKEDISPATCH_SSH__PROXY_JUMP` | Optional `ssh -J` jump host. | - | snakedispatch |
| `SNAKEDISPATCH_SSH__COMMAND_TIMEOUT` | Timeout in seconds for a single SSH command. | `120.0` | snakedispatch |
