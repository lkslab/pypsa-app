# Architecture

Generated from module docstrings and feature-barrel comments; regenerate with `uv run python scripts/generate_architecture_docs.py`.

## Import contracts

### backend-layers

- Type: `layers`
- Layers, highest first:
  1. `pypsa_app.backend.api`
  2. `pypsa_app.backend.services : pypsa_app.backend.tasks`
  3. `pypsa_app.backend.kernel`
  4. `pypsa_app.backend.process : pypsa_app.backend.utils`

### lower-layers-never-see-fastapi

- Type: `forbidden`
- Source: `pypsa_app.backend.services`, `pypsa_app.backend.tasks`, `pypsa_app.backend.filters`, `pypsa_app.backend.utils`, `pypsa_app.backend.schemas`, `pypsa_app.backend.observability`, `pypsa_app.backend.referee`, `pypsa_app.backend.process`, `pypsa_app.backend.runtime_settings`
- Forbidden: `fastapi`, `pypsa_app.backend.api`

### record-doors

- Type: `forbidden`
- Source: `pypsa_app`, `agent`, `agent_contract`, `runner`
- Forbidden: `datarecord`
- Ignored imports:
  - `pypsa_app.backend.kernel.record -> datarecord`

### agent-stays-light

- Type: `forbidden`
- Source: `agent`, `agent_contract`
- Forbidden: `pypsa`, `pandas`, `duckdb`, `datarecord`

### recordstats-standalone

- Type: `forbidden`
- Source: `recordstats`
- Forbidden: `pypsa_app`, `agent`, `agent_contract`, `runner`, `fastapi`, `sqlalchemy`, `prefect`, `httpx`, `pydantic_ai`

### only-runner-imports-microsandbox

- Type: `forbidden`
- Source: `pypsa_app`, `agent`
- Forbidden: `microsandbox`

### runner-standalone

- Type: `forbidden`
- Source: `runner`
- Forbidden: `pypsa_app`, `agent`, `agent_contract`

### runner-toolkit

- Type: `forbidden`
- Source: `pypsa_app`, `agent`, `agent_contract`
- Forbidden: `runner.backend`, `runner.transport`, `runner.transports`, `runner.config`
- Open surface: `runner.caching`, `runner.control`, `runner.events`, `runner.models`, `runner.percall`, `runner.pixi`, `runner.plugin`, `runner.settings`, `runner.snakemake_args`, `runner.vmguest`, `runner.vmhost`, `runner.vmimage`, `runner.vmlaunch`, `runner.wrapper`
- Ignored imports:
  - `pypsa_app.backend.services.runs.compute.local -> runner.backend`
  - `pypsa_app.backend.services.runs.compute.local -> runner.transport`
  - `pypsa_app.backend.services.runs.compute.local -> runner.config`

### backend-never-imports-agent

- Type: `forbidden`
- Source: `pypsa_app`
- Forbidden: `agent`
- Ignored imports:
  - `pypsa_app.backend.api.routes.agent.sessions -> agent.inventory`
  - `pypsa_app.backend.services.agent.session -> agent.study_types`
  - `pypsa_app.backend.services.agent.knowledge_docs -> agent.deps`
  - `pypsa_app.backend.services.agent.knowledge_docs -> agent.inventory`
  - `pypsa_app.backend.services.agent.knowledge_docs -> agent.nested_agents`
  - `pypsa_app.backend.services.agent.knowledge_docs -> agent.prompt`
  - `pypsa_app.backend.services.agent.knowledge_docs -> agent.registry`

### contract-standalone

- Type: `forbidden`
- Source: `agent_contract`
- Forbidden: `pypsa_app`, `agent`, `pydantic_ai`, `sqlalchemy`, `fastapi`, `httpx`, `prefect`, `runner.backend`, `runner.transport`, `runner.transports`, `runner.config`

### agent-standalone

- Type: `forbidden`
- Source: `agent`
- Forbidden: `pypsa_app`

### service-domains

- Type: `layers`
- Containers: `pypsa_app.backend.services`
- Layers, highest first:
  1. `projects | map`
  2. `charts`
  3. `runs | networks | statistics`
- Ignored imports:
  - `pypsa_app.backend.tasks.run_flow -> pypsa_app.backend.services.networks.store`

## src/pypsa_app

### src/pypsa_app

PyPSA App

- `cli.py`: Command-line interface for PyPSA App.
- `manage.py`: Operator CLI for server-mode maintenance tasks.
- `worker.py`: Server-mode entrypoint that serves the background flows.

### src/pypsa_app/backend

- `__version__.py`: Package metadata from pyproject.toml
- `audit.py`: The one logger every client-relevant security event goes through.
- `cache.py`: Redis cache infrastructure, decorator, and in-process network cache
- `claims.py`: Row claiming across api instances: the DB clock, SKIP LOCKED and advisory locks.
- `database.py`: The engine and session factory, built on first use rather than on import.
- `errors.py`: The one exception type every client-facing refusal is expressed through.
- `liveness.py`: Which api instances are alive: registration, heartbeat and owner-gone checks.
- `main.py`: The ASGI application and everything that assembles it.
- `migrations.py`: Runtime Alembic operations: upgrade to head and guard the live schema.
- `models.py`: SQLAlchemy database models
- `pagination.py`: Shared pagination and sorting utilities for list endpoints.
- `permissions.py`: The instance-admin capability table.
- `policy.py`: Project-membership policy, who can do what on a project and why.
- `ratelimit.py`: Per route rate limiting, dependency-injected on top of the limits library.
- `runtime_settings.py`: Generic global key-value settings store.
- `settings.py`: Application configuration using environment variables

### src/pypsa_app/backend/api

- `backchannel_deps.py`: Scoped-credential dependencies every agent back-channel route takes.
- `deps.py`: FastAPI dependencies
- `error_handlers.py`: The exception handlers every deployment answers errors through.

### src/pypsa_app/backend/api/routes

- `auth.py`: Authentication routes: setup, register, login, logout, me, password change.
- `auth_oidc.py`: OIDC login/callback routes, the redirect dance and JIT-provisioning wiring.
- `charts.py`: Charts: stateless renders of an inline definition over a project's networks.
- `feedback.py`: User-facing feedback routes: rate/clear a message's thumb, submit a report.
- `plots.py`: The plot registry's two synchronous routes: discovery and render.
- `project_members.py`: Project-membership routes: list, add, change role, remove, and search for a user to add. Mounted alongside `projects.router`, so the guard ladder and 404-before-403 semantics come from the same `require_project` dependency.
- `project_networks.py`: A project's networks: the listing, and every read keyed by record path.
- `projects.py`: Project routes. A project owns its contents, so deleting one takes them with it.
- `reports.py`: Report CRUD.
- `runs.py`: Workflow run routes.
- `settings.py`: The instance-wide assistant connection and its curated model catalogue.
- `statistics.py`: The statistics route: one metric over one or several networks.
- `tasks.py`: Status and listing endpoints for background tasks
- `version.py`: Version information endpoints

### src/pypsa_app/backend/api/routes/admin

Admin routes (users, projects, runs, backends, cache).

- `backends.py`: Admin compute-backend management.
- `cache.py`: Admin routes for inspecting and clearing the Redis cache.
- `feedback.py`: Admin feedback listing: every rating and report, across every user.
- `meta.py`: Admin meta endpoints (permission catalogue).
- `projects.py`: Admin project listing (bypasses project-membership rules).
- `runs.py`: Admin run management routes (bypasses project-membership rules).
- `sessions.py`: Admin assistant-session management routes, bypassing session privacy.
- `users.py`: Admin user management routes.

### src/pypsa_app/backend/api/routes/agent

Agent routes (chat sessions and the service back-channel).

- `gallery.py`: The figure gallery: every chart the app can draw, for the Figures tab.
- `sessions.py`: Assistant chat sessions. Private to their creator, everyone else including admins gets 404 on the ordinary routes. A project's other members and editors reach a session's project-scoped side effects through the back channel instead, gated by role rather than ownership.
- `turns.py`: The agent's push route: numbered turn events in, an ack out.

### src/pypsa_app/backend/api/routes/agent/backchannel

Endpoints the agent service calls with a scoped credential.

- `artifacts.py`: Agent session artifact read/write/edit.
- `backends.py`: Backend registration from chat: probe an ssh alias, add it to the backends file.
- `bundle.py`: Agent bundle submission, its staging for a dry run, and its preview.
- `configs.py`: Workflow clone config discovery, so the assistant knows what it can run.
- `figure_bundles.py`: Project figure bundles over the back channel: a script's output uploaded as a bundle, a chart the app draws from the analyst's numbers, a session's own listing, and the detail and replace routes. Served by the project route (`api/routes/projects.py`) and here alike.
- `figures.py`: Session figures: a static image a turn attaches, and the assumptions chart.
- `files.py`: Agent session files: the sources of a bundle's `data` changes.
- `monitors.py`: Explicit monitor arming, for a run or task the model did not itself start.
- `network_analysis.py`: Agent statistics and figures over the project's networks.
- `networks.py`: Agent network listing and ad hoc SQL query over a network record.
- `reports.py`: Agent report read, edit and save, the assistant's own side of the report a project editor may also have open.
- `runs.py`: Agent run creation and status.
- `statistics.py`: Agent statistics over a scoped credential, same table as the public route.
- `workdir.py`: Agent workdir write guard lookup.
- `workflow.py`: Agent workflow clone.

### src/pypsa_app/backend/api/utils

- `plots.py`: Shared HTTP-shape helper for the plot registry's render routes.
- `streaming.py`: Shared HTTP streaming helpers.
- `task.py`: Task access control for the API layer.

### src/pypsa_app/backend/auth

Authentication module

- `authenticate.py`: Identity resolution: scoped-credential bearer, session and auth-disabled mode.
- `credentials.py`: Scoped credentials: one signed token binding a user, a project and a job.
- `federation.py`: JIT provisioning of a local user from a validated OIDC identity.
- `oidc.py`: OIDC client adapter for discovery, PKCE code flow, and ID-token validation.
- `password.py`: Argon2id password hashing for internal accounts.
- `session.py`: Redis-based session management

### src/pypsa_app/backend/filters

Filter AST + SQLAlchemy evaluator for list endpoints.

- `ast.py`: Filter Abstract Syntax Tree (AST) schema.
- `sqla.py`: Translate a FilterAst into a SQLAlchemy boolean expression.

### src/pypsa_app/backend/kernel

The kernel layer below the service domains: workdir paths, layout, record.

- `guest_stat.py`: Decode guest-written pseudo-symlinks left behind by a run microVM.
- `layout.py`: The workflow's declared layout: a root ``pypsa-app.yaml`` with ``pull`` and ``keep``.
- `record.py`: The app's write-side door to `datarecord`.
- `workdir.py`: Project workdir store, the one module that owns workdir paths.

### src/pypsa_app/backend/observability

- `correlation.py`: Correlation ids threaded through a request, a Prefect flow, or a task.
- `health.py`: Deep health checks, one verdict per dependency, computed at request time.
- `logging.py`: Log formatting for the `extra={...}` context, in text or one-JSON-line form.
- `metrics.py`: Prometheus /metrics, everything computed from the DB and TickHealth per scrape, mirroring health.py's stance that nothing here is in-process state. A server-mode run finishes in the worker process, so counting runs in the API process would just be wrong.
- `tracking.py`: Sentry init, opt-in and off unless a DSN is configured.

### src/pypsa_app/backend/process

- `command.py`: The one place a one-shot subprocess runs from in the backend.

### src/pypsa_app/backend/referee

The referee: mechanical oracles that check an agent bundle, not model quality.

- `bundle.py`: The bundle contract: typed Python spec for zygon's contracts/BUNDLE.schema.yaml.
- `bundle_static.py`: Every static check a bundle passes before it runs, in one call.
- `citations.py`: Shared citation resolver: the referee's own allowed edge into the agent package.
- `config_semantics.py`: The config-semantics check: what pypsa-eur's config schema cannot say about an `adjustments` or cost-overwrite change, so a run never silently ignores it.
- `config_static.py`: The config-static check: does a bundle's config surface actually exist, type-check, and get read by the model?
- `extraction.py`: The extraction check: do a bundle's extraction scripts run, and do they emit what they declared?
- `frame.py`: The frame check: a bundle's study-frame keys against the specs.
- `methods.py`: Method cards' own execution entries, the layer the fold applies under a bundle's changes.
- `network_asserts.py`: The network-asserts check: did the folded bundle's cited interventions demonstrably land in the network?
- `rule_chain.py`: The rule-chain check: a rule the bundle stages never solves the network.
- `rule_names.py`: The rule-names check: does every helper a staged rule file calls exist?
- `scenario_effects.py`: The scenario-effects check: did a scenario's own changes reach its network, and did the study's CO2 cap bind?
- `specs.py`: The specs contract: settled study framing as typed keys, value plus a one-line why.
- `verdict.py`: The referee's result type: a PASS/WARN/FAIL/SKIP collector.

### src/pypsa_app/backend/schemas

Pydantic schemas for API request/response models.

- `agent.py`: Agent chat schemas. Message parts are a discriminated union like report blocks.
- `artifacts.py`: Schemas for the agent artifact back-channel: specs.yaml, bundle.yaml, and the session's authored files.
- `auth.py`: Authentication request and response schemas
- `backend.py`: Backend schemas.
- `cache.py`: Cache response schemas
- `charts.py`: Chart schemas: the render request and its response.
- `common.py`: Common response schemas shared across routes
- `feedback.py`: Feedback request and response schemas: turn ratings and general reports.
- `figures.py`: Custom figure bundle schemas: what the project route and the agent's project-figure back channel serve for a `.pypsa-app/figures/<id>/` bundle.
- `network.py`: Network response schemas
- `plots.py`: Plot registry schemas: discovery, render request/response.
- `project.py`: Project request and response schemas
- `report.py`: Report schemas: metadata in the row, the markdown body in a workdir file.
- `run.py`: Run response schemas
- `settings.py`: Instance-wide assistant connection and curated-model schemas.
- `statistics.py`: The statistics response, one tidy table.
- `task.py`: Task response schemas
- `version.py`: Version response schemas

### src/pypsa_app/backend/services

Backend services: the root holds only `execution.py`, the rest live in packages.

- `execution.py`: The backend's client of runner's per-call execution shape.

### src/pypsa_app/backend/services/accounts

Accounts: authentication, user management and account emails.

- `auth.py`: Auth service: setup, register, login, sign-out, and password change.
- `email.py`: Email notification service using SMTP.
- `users.py`: Users service: admin list/stats/create/role/approve/reset/disable/enable/delete.

### src/pypsa_app/backend/services/agent

Agent-facing services: sessions, turns, reports, artifacts.

- `artifacts.py`: Artifact service: specs.yaml and bundle.yaml, both session-dir files.
- `assumptions_figure.py`: The techno-economic sign-off figure: the costs the optimiser will be told.
- `assumptions_plan.py`: What the assumptions chart shows for a study: the plan and its defaults.
- `backends.py`: Register a `slurm-ssh` backend from an ssh alias, behind the chat `add_backend` tool.
- `bundle.py`: Turning a verified bundle into the study's run: one submission, one DAG.
- `capability.py`: Whether the assistant is usable, and which models it may run.
- `client.py`: HTTP client for the agent service.
- `endpoint.py`: Where the backend reaches the agent service.
- `errors.py`: Agent-session errors shared across modules.
- `feedback.py`: Feedback service: rate/clear a message, submit a report, list and hydrate.
- `figure_draw.py`: Draw a chart through a figure template and store it as a project figure bundle.
- `figure_gallery.py`: The figure gallery: every chart the app can draw, under production inputs.
- `figure_templates.py`: Figure templates: the one layout of every standard chart the assistant draws.
- `figures.py`: Figures a turn drops into chat.
- `handover.py`: The study's end: a passed submission's solved networks close the study.
- `history.py`: Turn a session's message log into the agent service's history entries.
- `knowledge_docs.py`: What a session's agent read beyond its files, served to an observer.
- `landing.py`: The landing state a session's turn starts from: its networks and specs.
- `llm.py`: The instance-wide assistant connection and its curated model catalogue.
- `local_process.py`: The local-mode agent: one supervised subprocess serving over a Unix socket.
- `model_profile.py`: Model execution profiles: what a bundle's run needs to invoke a model the way its Snakefile does, and the config layering the fold reproduces.
- `monitor_subjects.py`: The narrow read/revoke surface other service domains use on monitors, by subject id.
- `monitors.py`: The monitor state machine (arm, evaluate, expire, claim).
- `network_charts.py`: Chart payloads for the app's standard network figures, read off a record.
- `network_data.py`: Statistics over the project's networks for the agent's network analyst.
- `network_figures.py`: Draw one of the app's standard network figures for a session.
- `renewable_profiles.py`: Capacity factor ranges from the checkout's renewable profiles.
- `resume.py`: Deliver a settled monitor's outcome into its session as a fresh turn.
- `retitle.py`: The api's half of titling: which plan, if any, a turn's request carries.
- `run_view.py`: Project-scoped run view for the assistant: status, live jobs, console tail.
- `session.py`: Agent session lifecycle outside the routes, so the project cascade can reuse it.
- `session_files.py`: Session files: what a session's agents author for the workflow to read.
- `session_report.py`: A session's own report: one row, created lazily on first write.
- `skills.py`: The session's loaded-skill set: written when a turn persists or a study closes.
- `stage.py`: Where a session's study stands, read off its artifacts and runs.
- `staging.py`: The staged files a submission carries in its own directory.
- `status.py`: The one writer moving an agent message off ``streaming``.
- `turn_ingest.py`: Push ingestion: the api's half of a turn the agent runs on its own.
- `turn_log.py`: Per-turn event log with memory and Redis stream implementations.
- `turn_open.py`: The shared turn-opening core, and the interactive chat opener built on it.
- `turn_spec.py`: The frozen turn-opening spec and the enrichment that fills it into a wire request.
- `turn_stream.py`: The viewer's SSE stream of a turn, read from the turn log.
- `versions.py`: The active thread of a session and the versions of its last reply.
- `workflow_configs.py`: Config files a workflow clone actually ships, so the assistant knows what it can run.

### src/pypsa_app/backend/services/charts

Charts as definitions (source, form, query, networks), drawn as ECharts options.

- `aggregate.py`: One statistics query over one network, collapsed onto two grouping columns.
- `cache.py`: The chart render cache: an in-process LRU in front of the Redis layer.
- `carriers.py`: Carrier colours and nice names as the records declare them.
- `definition.py`: A chart definition: which source draws which form of what query on which networks.
- `directive.py`: The inline `::chart{...}` report directive: write and parse.
- `encoding.py`: Which frame column goes where: the one rule behind every generic chart.
- `registry.py`: The source registry: listing and the one render entry point for a definition.
- `render.py`: Rendering a chart definition: records from its networks, through the cache.
- `source.py`: The protocol every chart source satisfies.
- `spec.py`: The rendered chart: a theme-neutral option plus what styles it.
- `titles.py`: A chart's default title, derived from its definition.

### src/pypsa_app/backend/services/charts/compilers

Compilers: tidy frames to theme-neutral ECharts options, no colours.

- `axes.py`: Axes, grid, legend and tooltip shared by the cartesian compilers.
- `bars.py`: Bar charts: one bar per x category, one series per series value.
- `duration.py`: Duration curves: each series sorted descending over the share of snapshots.
- `facets.py`: Facets: one frame fanned out into panels on ECharts grids with shared axes.
- `frames.py`: Frame to series plumbing shared by the compilers.
- `geo.py`: Pies on a map: one pie of capacity by carrier at every located bus.
- `graph.py`: The conversion graph: bus carriers as hubs, components drawn between them.
- `heatmap.py`: Heatmaps: time on x, one row per series value, colour by value.
- `lines.py`: Line and area charts over a time or category x.
- `sankey.py`: Sankeys: weighted edges between named nodes, loops ended in a `back to` leaf.
- `treemap.py`: Treemaps: an outer group, its members inside, sized by value.

### src/pypsa_app/backend/services/charts/sources

Sources: one module per chart source, each exposing a `SOURCE` instance.

- `attribute.py`: The `attribute` source: any component attribute, over its members or over time.
- `capacity_map.py`: The `capacity_map` source: capacity by carrier as a pie at every bus.
- `conversion_graph.py`: The `conversion_graph` source: what converts into what, by carrier.
- `cost_treemap.py`: The `cost_treemap` source: system cost by bus carrier, then carrier.
- `sankey.py`: The `sankey` source: a network's energy balance as flows between carriers.
- `statistics.py`: The `statistics` source: any statistics query, drawn as one of six forms.

### src/pypsa_app/backend/services/figures

Figure artifacts: the figure.json spec validator and the project figure bundles.

- `bundles.py`: Custom figure bundles: `.pypsa-app/figures/<id>/` dirs holding `figure.json`, `generate.py` and `meta.json`, written and validated only by the api.
- `spec.py`: Validates a figure.json chart artifact: an ECharts option plus its datasets.

### src/pypsa_app/backend/services/map

The map lens: what is lens-specific and nothing shared.

- `catalog.py`: The map lens' source catalog: the attributes a component type can be drawn by.
- `frames.py`: The map lens' time-varying metrics: energy balance per bus, flow per branch.
- `geo.py`: The map lens' payload, one bus carrier's locations, branches, units and conversions.
- `metrics.py`: The map lens' capacity metrics, per bus/carrier and per transmission branch.

### src/pypsa_app/backend/services/networks

Network records: the store, loading, statistics, export and the query door.

- `export.py`: Exporting a network record back to a netCDF file on demand.
- `info.py`: A network record's headline facts: axes, component counts, `n.meta` and facets.
- `load.py`: Loading a `pypsa.Network` back out of a record, cached and collected.
- `sql.py`: Read-only ad hoc SQL over a record, for the agent's `query_network` tool.
- `statistics.py`: Functions for generating PyPSA statistics and plots
- `store.py`: A project's networks, as the records its workdir holds.
- `tables.py`: Paged reads of a component's static table, for the network component route.

### src/pypsa_app/backend/services/plots

The plot kind registry: `get_kind`/`all_kinds`, registered by module import.

- `attribute.py`: The `attribute` plot kind: any component's source, over its members or over time.
- `base.py`: The plot registry's abstract contract: what every registered kind implements.
- `cache.py`: The plot render cache: an in-process LRU in front of the Redis layer.
- `capacity.py`: The four capacity kinds: installed, optimal, expanded, capex.
- `energy.py`: The `energy_balance` plot kind: per-step time series, or a per-total bar.
- `options.py`: ECharts option builders shared across plot kinds.
- `price.py`: The `marginal_price` plot kind: mean marginal price of the X buses, per step.
- `service.py`: The plot registry's service entry points: `render_plot`, `render_batch`, `kind_infos`.
- `transmission.py`: The `transmission` plot kind: capacity (a bar over branch carriers) or flow (a time series of the `generators`-weighted mean `p0`, summed by carrier).

### src/pypsa_app/backend/services/projects

Project lifecycle: creation, membership, registry, git and workflow.

- `config_deviations.py`: Semantic config diff. Which knobs a config changes vs the workflow default.
- `git.py`: Read-only git access to a project's workflow clone.
- `members.py`: Project-membership service: add, promote/demote, remove and search members.
- `open_file.py`: Opening one network file from the user's own disk as a new project.
- `project.py`: Project listing, creation and the cascade that empties one on delete.
- `registry.py`: Adopting a directory on this machine as a project.
- `workflow.py`: The workflow clone, the ground truth a project's runs execute from.

### src/pypsa_app/backend/services/reports

Reports: report documents and the cell runs that execute their code.

- `cell_runs.py`: Report cell runs: the fence extractor, the run rows, and the sidecar.
- `report.py`: Reports: owns the row+file invariant, plus response assembly.
- `run_push.py`: Push ingestion for report cell runs: the api's half of a detached agent job.

### src/pypsa_app/backend/services/runs

Run lifecycle: dispatch, control, reconciliation, storage, compute backends.

- `access.py`: Which compute backends a user may run on, and which one a run request picks.
- `backend_registry.py`: Registry mapping backend IDs to `ComputeBackend` instances, and the startup DB sync that feeds it.
- `backends_file.py`: Parses `BACKENDS_FILE` (backends.yaml) into typed backend specs.
- `callback.py`: Notifying an external system that a run changed status.
- `config_snapshot.py`: Capture the config file a run launched with, as a text snapshot.
- `control.py`: Cancel and delete for a run: settle the row, then stop the job.
- `dispatch.py`: Dispatching a new run onto the one run flow, local or HPC alike.
- `failures.py`: Summarises a failed run's jobs for the assistant.
- `job_logs.py`: Enrich failed job rows with the tail of the logs their rule wrote, and of the scheduler's own log when those name no cause.
- `limits.py`: The Prefect global concurrency limits that queue runs.
- `logs.py`: Console-tail generators over a run's app-side log (``services/runs/storage.py``).
- `queries.py`: Run listing/filtering, shared by the resource and admin routes.
- `reconcile.py`: Prefect-state reconciliation: the crash net for non-terminal runs.
- `record.py`: Projects the backend's event stream onto ``run_jobs`` rows.
- `spawners.py`: Boot-time verification of the agent spawner, and the shared health payload shape it answers with.
- `status.py`: Status mapping from Prefect's vocabulary to the app's coarse RunStatus.
- `storage.py`: App-side per-run console log storage under ``settings.runs_path``.
- `tasks.py`: The caller's owned background tasks, listed with a live Prefect state.

### src/pypsa_app/backend/services/runs/compute

`ComputeBackend`: the seam between run orchestration and where a job runs.

- `local.py`: `LocalComputeBackend`: `ComputeBackend` over an in-process `ShellBackend`.
- `slurm_env.py`: The `slurm-ssh` backend's environment setup: pixi bootstrap and a Slurm install job.
- `slurm_ssh.py`: `SlurmSshComputeBackend`: `ComputeBackend` for a `slurm-ssh` row.
- `ssh.py`: `SshSession`: one ControlMaster ssh connection to a slurm-ssh backend's login node, over the system `ssh`/`rsync` binaries via `run_command`.

### src/pypsa_app/backend/services/statistics

Record-backed statistics shared by the chart sources and the map lens.

- `service.py`: A statistics query as a JSON-ready table, shared by the route and the agent.
- `sources.py`: Component-agnostic machinery for resolving and reading one record "source".
- `support.py`: What the map and plots can show of a record, and the refusal for the rest.
- `time.py`: Shared window/step machinery for the map lens' time-varying queries.

### src/pypsa_app/backend/tasks

Background flows, their serving layer, and dispatch helpers.

- `conversions.py`: Queueing network conversions, for the listing and for triggers without a request.
- `dispatch.py`: Submitting background flows and answering status polls.
- `flows.py`: Prefect flows for long-running PyPSA operations
- `reaper.py`: The reaper: settle rows whose owner stopped heartbeating.
- `run_flow.py`: The one Prefect flow every run executes as, local or HPC alike.
- `serving.py`: Publishing the background flows to a Prefect serve loop.
- `tick.py`: The periodic tick: reap, reconcile runs, evaluate monitors, resume settled turns.

### src/pypsa_app/backend/utils

- `allowlists.py`: What the API accepts for statistics and visualisations.
- `errors.py`: Error sanitization for user-facing task responses.
- `refs.py`: Builders for inline reference directives like `:run{id="..."}`, distinct from the block `::chart{...}` directive, plus the parser that finds them in a document.
- `serializers.py`: Serialization utilities for converting data structures to JSON
- `uploads.py`: Streaming an incoming file to disk under a size limit.
- `validation.py`: Input validation utilities (paths, URLs) to prevent traversal and SSRF.

### src/pypsa_app/backend/workflows

Workflow profiles: per-model data (repo, pin, config layout, run templates).

- `profile.py`: Workflow profiles: per-model data loaded from packaged YAML.

### src/pypsa_app/scenarios

Frozen development scenarios: a project's state recorded once and restored into a fresh data dir on start.

- `__main__.py`: `python -m pypsa_app.scenarios`: record, list and restore scenarios.
- `manifest.py`: A scenario's on-disk layout and the row codec both directions share.
- `record.py`: Recording: one provisioned project's closure, written as a scenario.
- `restore.py`: Restoring: a recorded scenario inserted into the current data dir.

## src/agent

### src/agent

Agent service. Runs the assistant loop for pypsa-app.

- `artifact_tools.py`: Tools over the artifact back-channel: the consultant's specs.yaml.
- `assumptions_planner.py`: The assumptions planner: a nested agent that decides what the sign-off chart shows for this study.
- `back_channel.py`: The one way an agent tool calls the app's back channel, and its error policy.
- `bundle_tools.py`: The submit_bundle and close_study tools, the turn's way to run a verified bundle and to end the study over its results.
- `cell_jobs.py`: Detached cell-run jobs: a report's cells run on the agent and push to the api.
- `chart_tools.py`: Chart tools: source discovery and chart creation over the app's back channel. A chart is a definition the app renders live, so neither tool needs an exec config, only a project.
- `check_tools.py`: The check_specs tool, a read-only self-check over specs.yaml.
- `context.py`: Loader for the assistant's context tree, the markdown source of every instruction the model reads.
- `decide.py`: Structured decisions over a state: named questions in, typed answers out.
- `deps.py`: Per-turn dependencies threaded through the agent's tools.
- `diagnostician.py`: The diagnostician subagent: why a run failed, and a dry-run-checked config fix.
- `events.py`: The turn event vocabulary and the node streamer that produces it.
- `exec_tools.py`: The exec tools' implementations, shared by the assistant and its subagents.
- `figure_tools.py`: Custom figure bundle tools plus the plain static-image attach.
- `inventory.py`: The tool definitions a turn hands the model, listed for an observer.
- `jobs.py`: Detached jobs: a turn or cell run executes on the agent, not on its request.
- `knowledge_tools.py`: Retrieval tools over the assistant's knowledge base.
- `llm.py`: Build a PydanticAI model from the per-turn config.
- `loop.py`: Translate one PydanticAI run into the turn event protocol.
- `main.py`: Agent service FastAPI app: assistant + execution host.
- `nested_agents.py`: The subagents an observer can inspect, by name.
- `network_analyst.py`: The network analyst: a nested agent that charts one project network, or a set of them side by side.
- `network_tools.py`: The main agent's plotting dispatch: chart one project network, or a set.
- `plot_tools.py`: Plot registry tools: discovery and deterministic render, over the same registry the report page's own plot component draws from. Both only reach the app's back channel, so they need a project but no exec config.
- `policy_researcher.py`: The policy researcher: a nested agent that reads the policy registry.
- `policy_tools.py`: Policy registry tools over `agent.registry`, ported from zygon's registry.py.
- `project_dir.py`: Project-directory readiness: the exec/project prepare-gates and the path guards every project-scoped tool shares.
- `project_tools.py`: The project floor: networks, the workflow clone, files.
- `projections.py`: What of a knowledge card or a policy table the model is allowed to see.
- `prompt.py`: The instruction text a turn hands the model, composed from the context tree.
- `push.py`: Push a turn's events to the api: numbered, batched and retried.
- `registry.py`: Query the assistant's policy registry, ported from zygon's registry.py.
- `results_analyst.py`: The results analyst: a nested agent that reads a settled scenario set and charts it.
- `run_tools.py`: The post-oracle results analysis, a nested `results_analyst` dispatch.
- `runner.py`: The Runner: a nested agent that writes bundle.yaml, the recipe a submission runs.
- `runner_tools.py`: The compile_bundle tool: the consultant's one way to get bundle.yaml written.
- `runs_tools.py`: The `runs` toolset: `diagnose_run` over the diagnostician, plus the live-run tools `get_run_status` and `cancel_run`.
- `scope_tools.py`: The consultant's two research dispatches: scope a question, research policy.
- `scoper.py`: The scoper: a nested agent that reads the knowledge base for one question.
- `settings.py`: The agent service's own environment configuration.
- `skill_tools.py`: The `load_skill` tool and the toolsets in effect for a turn's loaded skills.
- `study_types.py`: The study-type registry: the landing tiles a chat can be opened from.
- `subagent.py`: Run a dev nested agent inside an outer turn's tool call.
- `subagents.py`: Subagent definitions, the registry, and its boot-time check against the tree.
- `telemetry.py`: OpenTelemetry tracing for assistant turns, gated on the OTLP endpoint env var.
- `title.py`: One-shot title generator, for both a session and a project. User text plus assistant text in, a short title out, no tools and no conversation state carried across calls. `TitleRequest.kind` picks the instruction and the module-level `Agent` `generate_title` dispatches to: `"session"` (the default, `title_agent`, the context tree's `title` fragment) or `"project"` (`project_title_agent`, the `project-title` fragment).
- `tools.py`: The assistant agent: one pydantic-ai `Agent`, Bob's, its toolsets, its skills and its instructions.
- `toymodel_tools.py`: The playground's tools over the toy models in the knowledge base.
- `workdir.py`: What the workdir and run tools do, behind the agents that call them.

## src/agent_contract

### src/agent_contract

The wire contract shared by the backend and the agent service.

- `errors.py`: The codes a back-channel refusal carries when its status alone is ambiguous.
- `knowledge.py`: Typed loader for the assistant's knowledge base.
- `questions.py`: The question card the assistant posts into the chat, the one shape its tool arguments, the `question` turn event, the stored message part and the frontend type share.
- `schemas.py`: Wire schemas between pypsa-app and the agent service.
- `skills.py`: The skill names both sides agree on.

## src/runner

### src/runner

runner - a toolkit for running workflow jobs in processes and microVMs.

- `backend.py`: `ShellBackend`, runner's whole orchestration, over a `Transport`.
- `caching.py`: Snakemake's between-workflow cache layout, shared with the app's local flow.
- `config.py`: runner's one config model.
- `control.py`: The control-directory path contract every run's files live under.
- `events.py`: Parsing helpers for the JSONL event stream the logger plugin writes.
- `models.py`: Pydantic models for a job's request and status shapes.
- `pixi.py`: The pixi version the app pins, and where its release assets are downloaded from.
- `settings.py`: The one `VM_*` settings surface: every knob a microVM host needs, shared by the three job classes that ever boot one (the assistant's tool-call VM, its snakemake dry-run, and a real workflow run).
- `snakemake_args.py`: The one owner of snakemake CLI semantics: parse, merge and render the sticky last-flag-wins flag family, refuse the denied flags everywhere and the app-owned reserved flags at the client boundary.
- `transport.py`: The abstract execution boundary every runner command runs through.
- `vmguest.py`: The guest env dicts, per-mount constructors, and quota and git-dir constants that make up the microVM guest environment shared by the run transport and the per-call runtime (`runner.percall.vm`).
- `vmhost.py`: Pure host facts for the microVM runtime, KVM device access, kernel floor, CPU count and memory.
- `vmimage.py`: Guest image resolution shared by the agent's tool runtime and runner's microVM transport, over the microsandbox SDK.
- `vmlaunch.py`: The one VM launch path: the only module under `src/runner/` that calls `Sandbox.create`.
- `wrapper.py`: The bash wrapper script that launches one Snakemake run.

### src/runner/percall

runner's per-call execution shape: ephemeral, one call, one executor.

- `admission.py`: VM admission: bounded, in-process global and per-user concurrency caps.
- `cell_driver.py`: Self-contained IPython cell driver for report cell execution.
- `cell_run.py`: run_cells: drives `cell_driver.py` through the generic `stream_script` seam. Yields a `started` event as each cell begins, one `cell` event per finished cell, and a terminal `end` event, so the route can forward the same stream as NDJSON without buffering the whole run.
- `executor.py`: Command execution seam for per-call execution.
- `figure_run.py`: run_figure_script: a thin mapping wrapper over the generic script-running seam (`runner.percall.script_run.run_script`), shared by the `create_figure`/`regenerate_figure` tools and the human pill's regenerate flow.
- `files.py`: Race-safe file opening for per-call execution and the tools around it.
- `models.py`: Wire models for per-call execution: the exec limits, a project's network records and the project payload a call runs against.
- `runtime.py`: The tool-call execution runtime seam.
- `script_run.py`: The generic script-running seam: one script, one reserved output path passed as `sys.argv[1]`, shared by every caller that hands the model a script to execute against a project's records.
- `vm.py`: The microVM runtime: `ExecRuntime` and `Executor` over the microsandbox SDK.
- `vmstream.py`: The per-call microVM exec event pump: draining a handle's event stream into buffers, or into a line queue under a deadline and a backlog cap.

### src/runner/plugin

Access to the standalone logger plugin's source, as package data.

- `snakemake_logger_plugin_pypsa_app.py`: Standalone Snakemake logger plugin, turns log records into JSONL events.

### src/runner/transports

Transport implementations, process execution exposed eagerly, microVM wired lazily behind its own optional dependency.

- `microvm.py`: Transport that runs each job's wrapper as a named, detached microVM.
- `process.py`: Transport that runs commands and touches files on the local machine.

## src/recordstats

### src/recordstats

Statistics over stored network records, free of the app, the agent and any web stack.

- `aggregate.py`: Time and group aggregation, all in DuckDB.
- `assets.py`: The asset-port layer: one row per (component, scenario, name, port).
- `capacity.py`: Installed, optimal and expanded capacity.
- `costs.py`: The cost metrics: capex, installed and expanded capex, overnight cost, fom, opex.
- `engine.py`: The statistics engine: one query in, one tidy frame out.
- `errors.py`: The exceptions `recordstats` raises, plain exceptions with no HTTP status.
- `groupers.py`: The groupers a statistic can group by, as SQL over the asset-port rows.
- `market.py`: Market metrics: revenue, market value and bus prices.
- `operation.py`: Energy and operation metrics: balance, supply, withdrawal, transmission, curtailment and capacity factor.
- `query.py`: The one query model every statistics consumer passes, and its validation.
- `record.py`: Opening a stored network record for lazy reads.
- `time.py`: The step and window machinery the statistics engine buckets time with.
- `views.py`: The SQL views over an opened record, for every consumer that writes SQL.
- `vocabulary.py`: The statistics vocabulary the agent tool, chart sources and engine share.

## frontend/app/src/features

- `admin`: The admin domain's public surface is the page. The admin dialogs and confirm stay off this barrel, reached only through the shell's own dynamic import() (AppDialogs.tsx), so that lazy chunk keeps splitting.
- `assistant`: The assistant domain's public surface is the project workspace's chat panel, plus the naming of the knowledge documents its Context tab opens as tabs. `NewChatComposer` is not re-exported, its one cross-feature caller lazy-imports it directly for its own code-split chunk, the sanctioned barrel exception. `useFirstChatHandoff` lives under `stores/first-chat-handoff` instead of here for the same reason, so this barrel's static import doesn't drag that chunk into the gate's entry bundle.
- `auth`: The auth domain's public surface is the three unauthenticated pages the router mounts.
- `changes`: The changes domain's public surface is the pieces other domains embed.
- `charts`: Charts as inline definitions, drawn live. `ChartView` renders a definition for a project (`useChartRender` posts it to the stateless render route, binding the spec for the theme and width), `parseChartAttrs` and `parseChartDirective` convert between a definition and its `::chart{...}` directive.
- `feedback`: The feedback domain's public surface: the turn thumbs, embedded in ChatMessage's action row, and the admin Feedback tab, embedded in AdminPage like every other resource tab. The Send-feedback dialog is reached only through the shell's own dynamic import() instead, so that lazy chunk keeps splitting.
- `map`: The map domain's public surface is the lens the network lens toggle lazily mounts.
- `networks`: The networks domain's public surface is the tab-kind descriptor `TabPage` renders the network tab through. The networks dialogs and confirms stay off this barrel, reached only through the shell's own dynamic import() (AppDialogs.tsx), so that lazy chunk keeps splitting.
- `projects`: The projects domain's public surface is the routed list page, the workdir tree, and the new-project hook. The project dialogs and the shell's project confirm stay off this barrel, reached only through the shell's own dynamic import() (AppDialogs.tsx), so that lazy chunk keeps splitting. The file chooser is shared with the networks dialog, which imports a file the same way a project imports a folder.
- `reports`: The reports domain's public surface is the tab. The shell's report confirms stay off this barrel, reached only through AppDialogs.tsx's own dynamic import(), so that lazy chunk keeps splitting.
- `runs`: The runs domain's public surface is the chip other domains embed and run-completion notices. RunPage and the shell's run confirms stay off this barrel, reached only through their own dynamic import() so those lazy chunks keep splitting (RunPage is the run tab's content).
- `settings`: The settings domain's public surface is the assistant model panel, shown in the Settings dialog in local mode and mounted directly by Admin's Models tab. The Settings dialog stays off this barrel, reached only through AppDialogs.tsx's own dynamic import(), so that lazy chunk keeps splitting.
- `tables`: The tables domain's public surface is the lens the network lens toggle lazily mounts.
- `workspace`: The workspace domain's public surface is the content page a workspace tab renders and the frame the app shell wraps around it. The routed shell stays off this barrel, reached only through App.tsx's own dynamic import(), so that lazy chunk keeps splitting.
