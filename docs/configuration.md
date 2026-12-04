# Configuration Reference

Environment variables for PyPSA App.

The Mode column reads `both`, `server` or `local` for the app's own settings, the modes that may set the variable (read from the app's own env file); `vm` marks a variable that only the exec host reads (`VM_` prefix); `exec-host` marks a variable read by the separate exec host process (`EXEC_HOST_` prefix), which alone runs jobs and tool calls. Neither is set through the app's own env file. The Editable column reads `boot` (env or default only), `restart` (editable and stored, applied at startup) or `live` (applied at the next read) for the app's own settings, `-` for the exec host's.

## Application

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `MODE` | Deployment mode. local is single-user on SQLite, server is multi-user on PostgreSQL. | `local` | both | boot |
| `UPSTREAM_URL` | URL of the hosted pypsa-app instance this local install consumes services from (today: shared content store reads). | `` | local | live |
| `BASE_URL` | Publicly accessible URL of the application | `http://localhost:5173` | server | live |
| `DATA_DIR` | File storage directory to store application data and network files | - | both | boot |
| `PROJECTS_ROOT` | Root directory for project workdirs. Defaults to a directory inside data_dir. | - | server | live |
| `STORE_DIR` | Directory of the content-addressed store for run files fetched from compute backends. Defaults to a directory inside data_dir. | - | server | live |
| `FILES_INDEX_HASH_BUDGET` | Seconds a collect may spend hashing files on a compute backend while indexing its mirror. Files left unhashed are hashed on first fetch. | `30.0` | both | live |
| `FILES_CLAIM_WAIT` | Seconds a request waits for another request's fetch of the same file before it answers that the file is remote. | `30.0` | both | live |
| `FILES_INLINE_FETCH_MIB` | Largest total size in MiB of backend-only files a request fetches inline. A larger request answers that the files are remote. | `256` | both | live |
| `FILES_FETCH_CAP_MIB` | Hard cap in MiB on the total size of backend-only files one request may bring to the hub. A larger request answers too large. | `20480` | both | live |
| `MAP_STYLE_URL` | MapLibre style URL used for the map in light mode | `https://tiles.openfreemap.org/styles/positron` | both | live |
| `MAP_STYLE_URL_DARK` | MapLibre style URL used for the map in dark mode | `https://tiles.openfreemap.org/styles/dark` | both | live |
| `DEFAULT_MODEL` | Registry model id a new project is bound to when its creation names none, and the Projects page model select's preselection. | `pypsa-eur` | both | live |
| `KNOWLEDGE_DIR` | Registry root (holding `general/` and `models/`) to read the assistant's knowledge base from instead of the bundled one, e.g. from a checkout. Read in place, cards are re-read on every call. | - | both | live |
| `CORS_ORIGINS` | Comma-separated list of allowed CORS origins for the separate frontend | `http://localhost:5173,http://localhost:5174` | server | restart |

## Observability

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `LOG_FORMAT` | Log line format. Defaults to json in server mode, text in local mode. | - | both | boot |
| `SENTRY_DSN` | Sentry DSN. Unset disables error tracking entirely. | - | server | boot |
| `SENTRY_ENVIRONMENT` | Sentry environment tag. | `production` | server | boot |
| `TELEMETRY_LEVEL` | What assistant tracing exports. off exports nothing, whatever the OTEL endpoint says. metadata exports span names, timings, token counts, tool names and salted user and project hashes, no prompt, tool argument, tool result or message content. content also exports that content, for an instance whose users have been told. Any level other than off needs TELEMETRY_SALT. | `off` | both | boot |
| `TELEMETRY_SALT` | Per-instance secret that keys the user and project id hashes in exported traces. Required when TELEMETRY_LEVEL is not off. | - | both | boot |

## Database

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `DATABASE_URL` | Database URL (SQLite and PostgreSQL are supported). Defaults to a SQLite file inside data_dir. | - | server | boot |
| `DB_RESET_ON_DRIFT` | On boot, drop and recreate the schema instead of refusing when the database is stamped with an unknown revision. For disposable greenfield stacks (dev.pypsa.org) only, never production data. | `false` | server | boot |

## Authentication

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `SESSION_TTL` | Session time-to-live in seconds (default: 7 days) | `604800` | server | live |
| `AUTH_REGISTRATION_ENABLED` | Allow self-service account registration in server mode. | `false` | server | live |
| `AUTH_REGISTRATION_APPROVAL` | Require admin approval before a self-registered account can sign in. Off activates new accounts immediately. | `true` | server | live |
| `OIDC_ISSUER_URL` | OIDC provider issuer URL (e.g. https://accounts.example.com). Enables SSO login when set together with the client id and secret. | - | server | restart |
| `OIDC_CLIENT_ID` | OIDC client id registered with the provider. | - | server | restart |
| `OIDC_CLIENT_SECRET` | OIDC client secret registered with the provider. | - | server | restart |
| `OIDC_PROVIDER_NAME` | Label shown on the SSO login button. | `SSO` | server | live |
| `OIDC_JIT_ENABLED` | Provision a new user on first OIDC login. Off requires a user with a matching federated identity to already exist. | `true` | server | live |
| `OIDC_ONLY` | Disable password login. | `false` | server | live |
| `OIDC_INITIAL_ADMIN` | Email of the OIDC user to promote to admin on first login. | - | server | live |

## Networks

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `MAX_UPLOAD_SIZE_MB` | Maximum network file upload size in megabytes | `2000` | server | live |
| `RECORD_CACHE_SIZE` | Open network records kept per process; eviction drops the least recently opened one, closing it once idle. | `8` | both | boot |

## Worker

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `WORKER_KINDS` | Comma-separated capacities this worker claims, a subset of 'run', 'task' and 'turn'. | `run,task,turn` | both | restart |
| `WORKER_RUNS` | How many workflow runs one worker executes at once. Every run, local or HPC, only launches and polls a compute backend job, so a server worker can afford more than one. 0 never claims runs. | `2` | both | restart |
| `WORKER_TASKS` | How many short tasks (workflow clones, network reconciles) one worker executes at once. 0 never claims tasks. | `2` | both | restart |
| `WORKER_TURNS` | How many agent turns one worker executes at once. Turns run in the worker process and mostly wait on the model. 0 never claims turns. | `4` | both | restart |

## Runs

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `RUN_SYNC_INTERVAL` | Interval in seconds between background run-reconciliation cycles (the crash net that catches a run whose flow never got to report its own terminal status) | `10.0` | server | restart |
| `PIXI_PATH` | Pixi executable the local compute backend and the assistant's snakemake dry run use in-process. A bare name is resolved via PATH; a full path bypasses PATH lookup. | `pixi` | both | live |
| `RUN_MAX_QUEUE_AGE` | Maximum seconds a run may stay QUEUED before the reconcile loop fails the run with a 'no worker' reason | `1800` | server | live |
| `RUN_MAX_DURATION` | Maximum seconds a run may stay RUNNING before it is stopped and failed: the run's own supervisor stops it locally, the reconcile loop fails it | `259200` | both | live |
| `CALLBACK_URL_ALLOWED_DOMAINS` | Comma-separated list of allowed domains for run callback URLs (e.g. hooks.myorg.dev,example.com). Callbacks are rejected unless the host matches. Empty disables callbacks entirely. | `` | server | live |
| `STORE_BUCKET_ENDPOINT` | S3 endpoint URL of the shared content store bucket. | - | server | restart |
| `STORE_BUCKET_NAME` | Name of the shared content store bucket. | - | server | restart |
| `STORE_BUCKET_ACCESS_KEY_ID` | Access key id for the shared content store bucket. | - | server | restart |
| `STORE_BUCKET_SECRET_ACCESS_KEY` | Secret access key for the shared content store bucket. | - | server | restart |
| `STORE_BUCKET_REGION` | Signing region of the shared content store bucket. | `garage` | server | restart |
| `STORE_PRESIGN_SECONDS` | Lifetime in seconds of presigned bucket URLs. | `3600` | server | restart |
| `STORE_PART_SIZE` | Largest single object in bytes in the shared content store; the store keeps blobs above it as chunks of this size. The default is the AWS single-PUT limit, Garage accepts larger values. | `5368709120` | server | live |
| `STORE_LAZY_MIN_BYTES` | Smallest linked file in bytes the hub keeps as a dangling link into the tier when it materialises a project; it is fetched from the shared content store when someone opens it. Smaller files and git-tracked files are fetched up front. | `16777216` | server | live |
| `RUN_TOKEN_GRACE` | Seconds a run bearer token stays valid after its run finishes. | `3600` | server | live |
| `STORE_EXCLUDE` | Workdir path patterns excluded from every snapshot, as a JSON list of fnmatch patterns. A pattern also excludes everything under a matching directory, so `results` covers a whole directory. This is the one way to keep paths out of the store. | `[]` | server | restart |
| `BACKENDS_FILE` | Path to a YAML file declaring compute backends. Defaults to backends.yaml under data_dir. | - | both | live |

## Execution

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `EXEC_RUNTIME` | The runtime the exec host runs jobs and tool calls under, which this app expects it to report: 'disabled' refuses runs and tool calls, 'unsafe-process' runs them unconfined on the exec host, 'microvm' runs each in an ephemeral microVM. Local mode always resolves to 'unsafe-process' (see resolved_exec_runtime). | `disabled` | server | restart |
| `EXEC_HOST_URL` | Base URL of the exec host that runs jobs and tool calls. Required in server mode when EXEC_RUNTIME is not 'disabled'. | - | server | restart |
| `EXEC_HOST_SECRET` | Bearer secret the exec host requires; shared with it. Required whenever EXEC_HOST_URL is set. | - | server | restart |

## Agent

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `AGENT_LLM_API_KEY` | API key for the LLM provider. Optional for local endpoints. | - | both | live |
| `AGENT_LLM_BASE_URL` | OpenAI-compatible API base URL. OpenRouter by default, which reaches every provider through one key. OpenAI: https://api.openai.com/v1/. Ollama: http://localhost:11434/v1. | `https://openrouter.ai/api/v1` | both | live |
| `AGENT_TURN_TIMEOUT` | Wall clock limit in seconds for one agent turn. | `1800` (local), `600` (server) | both | live |
| `AGENT_EXEC_TIMEOUT` | Wall clock limit in seconds for one execution tool call. | `600` (local), `120` (server) | both | live |
| `AGENT_EXEC_OUTPUT_CAP` | Max bytes of combined stdout/stderr kept per execution call. | `262144` (local), `32768` (server) | both | live |
| `AGENT_EXEC_PYTHON` | Interpreter used for the run_python tool. | `python3` | both | live |
| `AGENT_DRYRUN_TIMEOUT` | Wall clock limit in seconds for one snakemake dry-run call. | `300` | both | live |
| `AGENT_TOOL_CALL_BUDGET` | Max tool calls in one agent turn. | `60` (local), `25` (server) | both | live |
| `AGENT_SUBAGENT_MODELS` | Model id per subagent name, as JSON. A named subagent runs on that model instead of the turn's; each id must be in the model catalogue. Checked at boot. | - | server | live |

## Redis

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `REDIS_URL` | Redis connection URL for caching (optional) | - | server | restart |
| `CHART_CACHE_TTL` | Time-to-live in seconds for the chart render Redis cache entries. | `86400` | server | live |

## Rate limiting

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `RATELIMIT_ENABLED` | Enable per route rate limiting. | `true` | server | restart |
| `RATELIMIT_DEFAULT` | Default per key rate limit applied to all routes | `120/minute` | server | restart |
| `RATELIMIT_LOGIN` | Rate limit for the auth routes (setup, register, login). | `5/minute;20/hour` | server | restart |
| `RATELIMIT_EXPENSIVE` | Rate limit for the app's expensive synchronous routes (network export, statistics and chart renders). | `60/minute;600/hour` | server | restart |
| `TRUST_CLOUDFLARE_IP` | Trust the CF-Connecting-IP header as the client IP for rate limiting. Only enable when the app sits behind a Cloudflare tunnel. | `false` | server | live |

## Email

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `SMTP_HOST` | SMTP server hostname (enables email notifications when set) | - | server | live |
| `SMTP_PORT` | SMTP server port | `587` | server | live |
| `SMTP_USERNAME` | SMTP authentication username | - | server | live |
| `SMTP_PASSWORD` | SMTP authentication password | - | server | live |
| `SMTP_USE_TLS` | Use TLS/STARTTLS for SMTP connection | `true` | server | live |
| `SMTP_FROM_ADDRESS` | Sender email address for notifications | `noreply@pypsa-app.local` | server | live |

## Sharing

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `SHARING_INSTANCE_VISIBLE_ENABLED` | Allow a project owner to mark their project instance-wide visible, granting every active user an implicit viewer role on it. Off refuses the flag everywhere: no implicit viewer, no listing, and responses report it false even where the row still carries it. | `true` | server | live |
| `SHARING_MEMBER_LOOKUP_ENABLED` | Allow substring matching when a project owner searches for a user to add as a member. Off restricts a search to an exact username or email match. | `true` | server | live |

## Billing

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `BILLING_CURRENCY` | Currency code the usage ledger and its prices are denominated in. | `EUR` | both | live |
| `BILLING_LLM_PRICES` | LLM price per model id, as JSON, in the billing currency per million tokens: {"model-id": {"input": 3, "output": 15, "cache_read": 0.3, "cache_write": 3.75}}. A model without an entry is metered at zero. | - | both | live |
| `BILLING_EXEC_CPU_HOUR_RATE` | Price of one exec-host cpu-hour in the billing currency, for run VMs, tool calls and dry runs alike. | `0` | both | live |
| `BILLING_BACKEND_CORE_HOUR_RATES` | Price of one core-hour per compute backend name, as JSON, in the billing currency. A backend without an entry is metered at zero. | - | both | live |
| `BILLING_ENABLED` | Gate turns and run dispatch on each user's wallet balance, and top wallets up monthly. Off leaves usage metered but never refused. | `false` | server | live |
| `BILLING_DEFAULT_MONTHLY_CREDIT` | Monthly credit in the billing currency that seeds each new wallet. Unset gives new wallets no monthly credit. | - | server | live |

## VM host

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `VM_IMAGE` | Guest image booted for every microvm job class - a snakemake dry-run, a real run, and the assistant's tool-call VM - a tarball path or a registry reference. Required wherever a microvm runtime boots any of them. | - | vm | - |
| `VM_PIXI_DIR` | Absolute path to the pixi directory: `cache` holds the package cache shared across every VM, `envs` the one installed environment per lock hash. Required wherever a microvm runtime is configured. | - | vm | - |
| `VM_INSTALL_CPUS` | vCPUs allotted to each environment install VM. | `2` | vm | - |
| `VM_INSTALL_MEMORY_MIB` | Memory in MiB allotted to each environment install VM. | `4096` | vm | - |
| `VM_INSTALL_ROOTFS_MIB` | Root filesystem size in MiB for each environment install VM. | `2048` | vm | - |
| `VM_INSTALL_TIMEOUT` | Seconds an environment install may take. Callers waiting on another install give up 60 seconds after this. | `1800` | vm | - |
| `VM_DOWNLOAD_CACHE_DIR` | Absolute path to Snakemake's shared download cache, mounted into every VM. | - | vm | - |
| `VM_STORE_DIR` | Absolute path to the run-files store volume: the content store and the shared output cache's tier root under `tier/`, the root the tool VM sees a per-project view of beside the legacy Snakemake cache. Required under `EXEC_RUNTIME=microvm`, the exec host refuses to start without it. | - | vm | - |
| `VM_CACHE_QUOTA_MIB` | Quota in MiB for a VM's shared cache bind mounts. | `512000` | vm | - |
| `VM_WORKDIR_QUOTA_MIB` | Quota in MiB for a VM's workdir bind mount. | `204800` | vm | - |
| `VM_TOOL_CPUS` | vCPUs allotted to each tool-call VM. | `2` | vm | - |
| `VM_TOOL_MEMORY_MIB` | Memory in MiB allotted to each tool-call VM. | `4096` | vm | - |
| `VM_TOOL_ROOTFS_MIB` | Root filesystem size in MiB for each tool-call VM. | `2048` | vm | - |
| `VM_DRYRUN_CPUS` | vCPUs allotted to each dry-run VM. | `2` | vm | - |
| `VM_DRYRUN_MEMORY_MIB` | Memory in MiB allotted to each dry-run VM. | `4096` | vm | - |
| `VM_DRYRUN_ROOTFS_MIB` | Root filesystem size in MiB for each dry-run VM. | `2048` | vm | - |
| `VM_RUN_CPUS` | vCPUs for a run VM. Unset resolves to the host's core count minus one (see resolved_run_cpus). | - | vm | - |
| `VM_RUN_MEMORY_MIB` | Memory in MiB for a run VM. Unset resolves to the host's memory minus headroom for the caller's concurrent-VM cap (see resolved_run_memory_mib). | - | vm | - |
| `VM_RUN_ROOTFS_MIB` | Root filesystem size in MiB for a run VM's guest disk. | `8192` | vm | - |
| `VM_RUN_ENV` | Extra environment variables for every run VM, e.g. a solver license path. Never overrides the guest's own keys. | `{}` | vm | - |

## Exec host

| Variable | Description | Default | Mode | Editable |
|----------|-------------|---------|------|----------|
| `EXEC_HOST_PROJECTS_ROOT` | Absolute path to the projects directory the exec host serves. | - | exec-host | - |
| `EXEC_HOST_MAX_VMS` | Cap on concurrently live run and call VMs together. | `4` | exec-host | - |
| `EXEC_HOST_BUSY_WAIT` | Seconds a tool call waits for a free VM slot before a 503. | `30.0` | exec-host | - |
| `EXEC_HOST_PIXI_PATH` | Path to the `pixi` binary. | `pixi` | exec-host | - |
| `EXEC_HOST_LAUNCH_TIMEOUT` | Seconds a launched run counts as queued while its pid file may still appear. | `10.0` | exec-host | - |
| `EXEC_HOST_HOST` | Interface the exec host binds. | `0.0.0.0` | exec-host | - |
| `EXEC_HOST_PORT` | Port the exec host binds. | `8000` | exec-host | - |
