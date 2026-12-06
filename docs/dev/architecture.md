# Architecture

Generated from module docstrings and feature-barrel comments; regenerate with `uv run --no-sync python tools/generate_architecture_docs.py`. Terms such as store, site tier, snapshot and proposal are defined in [the glossary](../glossary.md).

The chart pipeline end to end: [charts.md](charts.md).

## Import contracts

### backend-layers

- Type: `layers`
- Layers, highest first:
  1. `pypsa_app.backend.api : pypsa_app.backend.agent`
  2. `pypsa_app.backend.services`
  3. `pypsa_app.backend.workdir : pypsa_app.backend.schemas : pypsa_app.backend.auth : pypsa_app.backend.workflows : pypsa_app.backend.listing`
  4. `pypsa_app.backend.jobs : pypsa_app.backend.liveness : pypsa_app.backend.inloop`
  5. `pypsa_app.backend.database | pypsa_app.backend.models`
  6. `pypsa_app.backend.observability : pypsa_app.backend.process : pypsa_app.backend.utils : pypsa_app.backend.jobs_nudge : pypsa_app.backend.bucket`
  7. `pypsa_app.backend.errors : pypsa_app.backend.process_state`

### lower-layers-never-see-fastapi

- Type: `forbidden`
- Source: `pypsa_app.backend.services`, `pypsa_app.backend.auth`, `pypsa_app.backend.listing`, `pypsa_app.backend.utils`, `pypsa_app.backend.observability`, `pypsa_app.backend.process`
- Forbidden: `fastapi`

### settings-is-a-leaf

- Type: `forbidden`
- Source: `pypsa_app.backend.settings`
- Forbidden: `pypsa_app.backend.*`

### schemas-are-pure

- Type: `forbidden`
- Source: `pypsa_app.backend.schemas`
- Forbidden: `pypsa_app.backend.workdir`, `pypsa_app.backend.auth`, `pypsa_app.backend.settings`, `pypsa_app.backend.database`, `pypsa_app.backend.jobs`, `pypsa_app.backend.liveness`, `fastapi`

### routes-stay-thin

- Type: `forbidden`
- Source: `pypsa_app.backend.api.routes`
- Forbidden: `pypsa_app.backend.workdir`, `pypsa_app.backend.settings`, `pathlib`, `os`, `tempfile`

### record-doors

- Type: `forbidden`
- Source: `pypsa_app`, `runner`
- Forbidden: `datarecord`
- Ignored imports:
  - `pypsa_app.backend.workdir.record -> datarecord`

### recordstats-door

- Type: `forbidden`
- Source: `pypsa_app`, `runner`, `knowledge`
- Forbidden: `recordstats.*`

### routes-are-independent

- Type: `independence`
- Modules: `pypsa_app.backend.api.routes.*`

### route-subpackages-are-independent

- Type: `independence`
- Modules: `pypsa_app.backend.api.routes.*.*`

### models-is-a-leaf

- Type: `forbidden`
- Source: `pypsa_app.backend.models`
- Forbidden: `pypsa_app.backend.*`, `pypsa_app.worker`, `pypsa_app.cli`

### recordstats-standalone

- Type: `forbidden`
- Source: `recordstats`
- Forbidden: `pypsa_app`, `knowledge`, `runner`, `fastapi`, `sqlalchemy`, `httpx`, `pydantic_ai`

### knowledge-standalone

- Type: `forbidden`
- Source: `knowledge`
- Forbidden: `pypsa_app`, `runner`, `recordstats`, `pydantic_ai`, `sqlalchemy`, `fastapi`

### only-bucket-imports-boto3

- Type: `forbidden`
- Source: `pypsa_app`, `runner`, `recordstats`
- Forbidden: `boto3`, `botocore`
- Ignored imports:
  - `pypsa_app.backend.bucket.** -> boto3`
  - `pypsa_app.backend.bucket.** -> botocore`

### only-runner-vm-imports-microsandbox

- Type: `forbidden`
- Source: `pypsa_app`, `runner`, `recordstats`
- Forbidden: `microsandbox`
- Ignored imports:
  - `runner.vm.** -> microsandbox`

### runner-standalone

- Type: `forbidden`
- Source: `runner`
- Forbidden: `pypsa_app`, `knowledge`

### runner-toolkit

- Type: `forbidden`
- Source: `pypsa_app`
- Forbidden: `runner.backend`, `runner.transport`, `runner.transports`, `runner.config`, `runner.vm`, `runner.exechost.app`, `runner.exechost.settings`, `runner.exechost.__main__`
- Open surface: `runner.calls`, `runner.contentstore`, `runner.control`, `runner.envstore`, `runner.errors`, `runner.events`, `runner.exechost`, `runner.git`, `runner.local`, `runner.mirrorfiles`, `runner.models`, `runner.pixi`, `runner.plugin`, `runner.protocols`, `runner.runstate`, `runner.sitetier`, `runner.snakemake_args`, `runner.wrapper`
- Ignored imports:
  - `pypsa_app.backend.services.runs.compute -> runner.transports.slurm_ssh`
  - `pypsa_app.backend.services.runs.compute -> runner.transports.ssh`
  - `pypsa_app.backend.services.runs.compute.adapter -> runner.backend`
  - `pypsa_app.backend.services.runs.compute.adapter -> runner.config`
  - `pypsa_app.backend.services.runs.compute.adapter -> runner.transports.slurm_ssh`
  - `pypsa_app.backend.services.runs.compute.adapter -> runner.transports.slurm_envs`

### agent-above-services

- Type: `forbidden`
- Source: `pypsa_app.backend.agent`
- Forbidden: `pypsa_app.backend.database`, `pypsa_app.backend.models`, `pypsa_app.backend.auth`, `pypsa_app.backend.workdir`, `pypsa_app.backend.process`
- Open surface: `pypsa_app.backend.__version__`, `pypsa_app.backend.agent`, `pypsa_app.backend.alembic`, `pypsa_app.backend.api`, `pypsa_app.backend.boot`, `pypsa_app.backend.bucket`, `pypsa_app.backend.cache`, `pypsa_app.backend.errors`, `pypsa_app.backend.infrastructure`, `pypsa_app.backend.inloop`, `pypsa_app.backend.jobs`, `pypsa_app.backend.jobs_nudge`, `pypsa_app.backend.listing`, `pypsa_app.backend.liveness`, `pypsa_app.backend.main`, `pypsa_app.backend.migrations`, `pypsa_app.backend.observability`, `pypsa_app.backend.process_state`, `pypsa_app.backend.schemas`, `pypsa_app.backend.services`, `pypsa_app.backend.settings`, `pypsa_app.backend.spa`, `pypsa_app.backend.utils`, `pypsa_app.backend.workflows`

### worker-above-backend

- Type: `forbidden`
- Source: `pypsa_app.worker`
- Forbidden: `fastapi`, `pypsa_app.backend.api`

### backend-never-imports-worker

- Type: `forbidden`
- Source: `pypsa_app.backend`
- Forbidden: `pypsa_app.worker`
- Open surface: `pypsa_app.backend`, `pypsa_app.cli`
- Ignored imports:
  - `pypsa_app.backend.boot -> pypsa_app.worker.*`

### service-domains

- Type: `layers`
- Containers: `pypsa_app.backend.services`
- Layers, highest first:
  1. `agent`
  2. `study`
  3. `projects`
  4. `reports`
  5. `charts`
  6. `map | networks`
  7. `runs`
  8. `monitor_subjects | llm`
  9. `store`
- Ignored imports:
  - `pypsa_app.backend.services.runs.compute.adapter -> pypsa_app.backend.services.execution.local`
  - `pypsa_app.backend.services.charts.bind -> pypsa_app.backend.services.projects.files`
  - `pypsa_app.backend.services.charts.bind -> pypsa_app.backend.services.projects.workdir`
  - `pypsa_app.backend.services.charts.inputs.describe -> pypsa_app.backend.services.projects.workdir`
  - `pypsa_app.backend.services.networks.reconcile -> pypsa_app.backend.services.projects.publish`
  - `pypsa_app.backend.services.networks.records -> pypsa_app.backend.services.projects.publish`
  - `pypsa_app.backend.services.runs.dispatch -> pypsa_app.backend.services.projects.publish`

## Rules

Each line is the first paragraph of a `tests/structure` module's docstring.

- `tests/structure/test_architecture_docs.py`: Every Python module the architecture doc indexes carries a docstring.
- `tests/structure/test_binding_seam.py`: The binding seam: file-bound or network-bound is the schema's own field and the registry's `binds`, never an isinstance over variants.
- `tests/structure/test_calls_boundary.py`: The per-call executor seam, checked over the source tree and the agent's text tree.
- `tests/structure/test_check_compose.py`: The compose shape check over rendered-compose JSON fixtures.
- `tests/structure/test_checks_workflow.py`: Checks gates the merge queue through a fixed set of check names.
- `tests/structure/test_conftests.py`: The root conftest stays import-light, so suites without the app never load it.
- `tests/structure/test_docs_drift.py`: Prose docs name only what exists; operator docs name no source path.
- `tests/structure/test_fetch_pins.py`: `scripts/fetch_pins.py` against local bare repos standing in for the remotes.
- `tests/structure/test_layering.py`: Structural layering rules the `[tool.importlinter]` contract syntax cannot express, pinned so they cannot drift back.
- `tests/structure/test_microvm_import_isolation.py`: The app and the worker never import the microVM stack.
- `tests/structure/test_mode_reads.py`: Backend code reads the deployment mode in the assembly modules only.
- `tests/structure/test_nightly_workflow.py`: Nightly runs each suite as its own job, so one red suite never hides another.
- `tests/structure/test_no_sleep.py`: No test sleeps to wait for something.
- `tests/structure/test_no_workflow_names.py`: App code names no workflow; the end goal is that the app runs every supported upstream PyPSA workflow. Per-workflow knowledge has three homes: the manifest, the workflow's root `workdir-layout.yaml` and the knowledge tree per model, so adding a workflow is a manifest, a layout file and a knowledge model, no Python.
- `tests/structure/test_node_pin.py`: `.nvmrc` and the Dockerfile's node base image pin the same major.
- `tests/structure/test_patch_allowlist.py`: The patch allowlist: which in-tree targets a test may monkeypatch.
- `tests/structure/test_python_pin.py`: `.python-version` and the Dockerfile's python base images pin the same minor.
- `tests/structure/test_recordstats_door.py`: The `recordstats` door: export lists agree and importing it stays light.
- `tests/structure/test_recordstats_standalone.py`: The recordstats suite runs without the app, so the package stays extractable.
- `tests/structure/test_route_thinness.py`: Routes hold no ORM or session work, checked by the rules `sqlalchemy-import`, `session-call`, `schema-call` and `response-model`.
- `tests/structure/test_settings_classes.py`: Every setting carries an `editable` class marker.
- `tests/structure/test_test_imports.py`: No test module imports another test module or a conftest.
- `tests/structure/test_testbench_routes.py`: Every app route `tools/testbench` calls is served by the app.
- `tests/structure/test_vm_boundary.py`: The microVM package rule, checked with `ast` over the source tree.
- `tests/structure/test_walker.py`: The shared AST walker, exercised over files written to `tmp_path`.
- `tests/structure/test_wire_layer.py`: The wire schemas sit below the services: no heavy imports, plain helpers.
- `tests/structure/test_worker_kinds.py`: The KINDS table is the one place a job kind is described.

## src/pypsa_app

### src/pypsa_app

PyPSA App

- `cli.py`: Command-line interface for PyPSA App.

### src/pypsa_app/backend

- `__version__.py`: Package metadata from pyproject.toml
- `boot.py`: The lifespan, what the process does between starting and stopping.
- `cache.py`: Redis cache infrastructure
- `database.py`: The engine, sessions, and the primitives that differ by dialect.
- `errors.py`: The nine error kinds every client-facing refusal is expressed through.
- `infrastructure.py`: Server-mode infrastructure check, shared by the api boot and the worker.
- `inloop.py`: The in-loop job contract and `drive`, which runs and settles one job.
- `jobs.py`: Job primitives: enqueue, lease renewal, reclaim, release, fail, snooze, done, cancel, pruning.
- `jobs_nudge.py`: Wakeup hints for the worker loop, sent when a commit enqueues a job.
- `liveness.py`: Which api instances are alive: registration and heartbeat.
- `main.py`: The ASGI application factory.
- `migrations.py`: Runtime Alembic operations: upgrade to head and guard the live schema.
- `process_state.py`: Process-wide singletons as explicit holders, built on first use.
- `settings.py`: Application configuration.
- `spa.py`: Serving the built frontend, its assets and the SPA fallback.

### src/pypsa_app/backend/agent

The assistant loop for pypsa-app.

Runs inside the worker as the `turn` job runner (`turn_job.py`), calling services directly with the turn's own `Access`.

The worker is trusted like the api, and the agent's own Python tools are trusted code, not model output. No service acts without an `Access`. The agent resolves a fresh one per call and passes it to the service, which checks the role. The agent layer imports nothing below services (the `agent-above-services` import contract), so it cannot reach the database, models or auth directly. A worker limited to turns (`WORKER_KINDS`) needs no backends file and holds no cluster keys. Only code the model writes crosses into the sandbox.

- `backends_tools.py`: The backends family: `add_backend`, local mode only.
- `bundle_reviewer.py`: The bundle reviewer subagent: a fresh read of the study's bundle before submit.
- `calls.py`: How an agent tool reaches the app: a service call over the turn's own `Access`.
- `charts_tools.py`: The charts family: chart creation from a typed definition, no exec needed.
- `compaction.py`: Context compaction: when a finished turn is too large, and the summary of it.
- `deps.py`: Per-turn dependencies threaded through the agent's tools.
- `diagnostician.py`: The diagnostician subagent: why a run failed, and a dry-run-checked config fix.
- `effects.py`: Tool effects declared at registration, read back from tool metadata.
- `events.py`: The turn event union and the node streamer that produces it.
- `exec_tools.py`: The exec family: code and file tools in the project directory, plus `dry_run`.
- `family.py`: The shared builder of a family's `instructions` callable.
- `instructions.py`: The assistant's instruction composers; `primary.INSTRUCTIONS` fixes their order.
- `knowledge_tools.py`: Retrieval tools over the assistant's knowledge base, one card per call, and the card index that closes the stable instruction prefix.
- `loop.py`: Translate one PydanticAI run into sink signals.
- `model.py`: Build a PydanticAI model from the per-turn config, over the OpenAI chat completions protocol.
- `networks_tools.py`: The networks family: listing the project's networks and their conversion state.
- `policy_tools.py`: Policy registry tools, one table per call.
- `primary.py`: The assistant agent: the tool families, each behind its own `available` gate.
- `reports_tools.py`: The reports family: reading, saving and editing a project's reports by slug.
- `runs_tools.py`: The runs family: dispatching, watching, cancelling and cloning, no exec needed.
- `skills_tools.py`: The skills family: `load_skill`, which adds a skill to the turn's loaded set.
- `study_tools.py`: The study family: thin wrappers over `services/study`, refusals as errors.
- `subagents.py`: The subagents family: definitions, the registry, `delegate` and the boot check.
- `telemetry.py`: OpenTelemetry tracing for assistant turns, gated on the telemetry level.
- `title.py`: One-shot title generator, for both a session and a project. User text plus assistant text in, a short title out, no tools and no conversation state carried across calls. `TitleRequest.kind` picks the instruction and the module-level `Agent` `generate_title` dispatches to: `"session"` (the default, `title_agent`, the context tree's `title` fragment) or `"project"` (`project_title_agent`, the `project-title` fragment).
- `tree.py`: Loader for the instruction tree, the markdown source of every instruction.
- `turn_job.py`: The domain of the worker's `turn` job: claim the message row, run the turn.

### src/pypsa_app/backend/api

- `cookies.py`: The session and OIDC state cookies, the HTTP face of identity.
- `deps.py`: FastAPI dependencies
- `error_handlers.py`: The exception handlers every deployment answers errors through.
- `no_store.py`: API responses are never stored by a shared cache unless a route says otherwise.
- `openapi_merge.py`: Fold `-Input`/`-Output` component pairs that recursive types split from one shape.
- `ratelimit.py`: Per route rate limiting, dependency-injected on top of the limits library.
- `sse.py`: Response class for server-sent event streams.
- `streaming.py`: Shared HTTP streaming helpers.

### src/pypsa_app/backend/api/routes

HTTP routes: thin adapters over services.

Queries, commits and refusals belong to a service; a route returns what one service call returns. `services/accounts/auth.py` and `users.py` are the reference shape.

- `auth.py`: Authentication routes: setup, register, login, logout, me, password change.
- `auth_oidc.py`: OIDC login/callback routes, the redirect dance and JIT-provisioning wiring.
- `boards.py`: A project's boards: read, add a figure, reorder, hide a figure, restore a slot.
- `charts.py`: Charts: stateless renders of an inline definition over a project's networks.
- `feedback.py`: User-facing feedback routes: rate/clear a message's thumb, submit a report.
- `me.py`: The current user's wallet and usage.
- `models.py`: The model registry: the registered models and their card metadata.
- `project_members.py`: Project-membership routes: list, add, change role, remove, and search for a user to add. Mounted alongside `projects.router`, so the guard ladder and 404-before-403 semantics come from the same `require_project` dependency; the owner gate sits in each service.
- `project_networks.py`: A project's networks: the listing, and every read keyed by record path.
- `projects.py`: Project routes. A project owns its contents, so deleting one takes them with it.
- `reports.py`: Report CRUD.
- `runs.py`: Workflow run routes.
- `settings.py`: The instance-wide assistant connection and its curated model catalogue.
- `store.py`: The shared content store API: pointers, object redirects and uploads.
- `version.py`: Version information endpoints

### src/pypsa_app/backend/api/routes/admin

Admin routes (users, projects, runs, backends, cache).

Combines per-resource sub-routers into a single `router` that `main.py` mounts under `/api/v1/admin`.

- `backends.py`: Admin compute-backend management.
- `cache.py`: Admin routes for inspecting and clearing the Redis cache.
- `feedback.py`: Admin feedback listing: every rating and report, across every user.
- `projects.py`: Admin project listing (bypasses project-membership rules).
- `runs.py`: Admin run management routes (bypasses project-membership rules).
- `sessions.py`: Admin assistant-session management routes, bypassing session privacy.
- `usage.py`: Admin usage over all users.
- `users.py`: Admin user management routes.

### src/pypsa_app/backend/api/routes/agent

Agent routes (chat sessions).

Combines sub-routers into a single `router` that `main.py` mounts under `/api/v1/agent`.

- `sessions.py`: Assistant chat sessions. Private to their creator, everyone else including admins gets 404 on the ordinary routes.

### src/pypsa_app/backend/auth

Authentication module

- `authenticate.py`: Identity resolution: session cookie and auth-disabled mode.
- `federation.py`: JIT provisioning of a local user from a validated OIDC identity.
- `oidc.py`: OIDC client adapter for discovery, PKCE code flow, and ID-token validation.
- `password.py`: Argon2id password hashing for internal accounts.
- `session.py`: Redis-based session management

### src/pypsa_app/backend/bucket

The shared content store bucket, one client per process.

- `client.py`: S3 client for the shared content store bucket.
- `tiered.py`: The content store over a local directory with the shared bucket behind it.

### src/pypsa_app/backend/listing

Filtering, sorting and pagination for list endpoints, free of FastAPI imports.

- `ast.py`: Filter Abstract Syntax Tree (AST) schema.
- `pagination.py`: Pagination and sorting utilities for list endpoints, free of FastAPI imports.
- `sqla.py`: Translate a FilterAst into a SQLAlchemy boolean expression.

### src/pypsa_app/backend/models

SQLAlchemy tables, their enums and the declarative base, one module per domain.

- `accounts.py`: Users, roles and federated identities.
- `agent.py`: Agent sessions, messages, runs, monitors, feedback and the model catalogue.
- `base.py`: The declarative base and the column helpers every table module shares.
- `boards.py`: Board entries: the figures a user pinned or hid on a record's board.
- `infra.py`: The job queue, worker instances and runtime settings.
- `metering.py`: The usage ledger.
- `networks.py`: Conversion verdicts on a project's network source files.
- `projects.py`: Projects and their members.
- `reports.py`: Reports.
- `runs.py`: Runs, their snakemake jobs and the compute backends they target.
- `store.py`: The shared content store: pointers, snapshot headers and publish requests.
- `study.py`: Agent studies and the runs that settle them.
- `wallets.py`: Wallets, the credit rules behind a user's ledger balance.

### src/pypsa_app/backend/observability

- `bootstrap.py`: Process setup: logging and error tracking, once per process.
- `correlation.py`: Correlation ids threaded through a request or a worker job.
- `health.py`: Deep health checks, one verdict per dependency, computed at request time.
- `logging.py`: Log formatting for the `extra={...}` context, in text or one-JSON-line form.
- `tracking.py`: Sentry init, opt-in and off unless a DSN is configured.

### src/pypsa_app/backend/process

- `command.py`: The one place a one-shot subprocess runs from in the backend.

### src/pypsa_app/backend/schemas

Pydantic schemas for API request/response models.

- `agent.py`: Agent chat schemas. Message parts are a discriminated union like report blocks.
- `agent_fork.py`: Request and response of the session fork route.
- `auth.py`: Authentication request and response schemas
- `backend.py`: Backend schemas.
- `boards.py`: Board wire types: the figures a record's board shows and how one is placed.
- `cache.py`: Cache response schemas
- `catalogue.py`: Catalogue schemas: the record profile and the charts a network can draw.
- `chart_inputs.py`: Schemas of the file-bound chart sources: the queries over a run's input files and the grid and geometry payloads they draw.
- `chart_style.py`: Chart presentation knobs: a typed `style` block and an allowlisted ECharts patch.
- `charts.py`: Chart schemas: the definition union, the data kinds a chart draws, the payload a source returns, and the render body and response.
- `common.py`: Common response schemas shared across routes
- `compare_rules.py`: The compare variant's rules over its own fields.
- `cost.py`: The cost block the session view and the run status carry.
- `directive.py`: The report directive grammar: attributes, leaf lines and inline refs.
- `exec.py`: Models for per-call execution: exec limits, records and the project payload.
- `feedback.py`: Feedback request and response schemas: turn ratings and general reports.
- `json_value.py`: The JSON value type shared by the study and chart schemas.
- `models.py`: The registry listing's wire shape, shared by the models route and the agent tool.
- `network.py`: Network response schemas
- `project.py`: Project request and response schemas
- `questions.py`: Scoping questions the agent asks as cards, and the answers that come back.
- `report.py`: Report schemas: metadata and the markdown body in the row.
- `run.py`: Run response schemas
- `session_events.py`: The session stream's wire vocabulary, one frame per SSE event keyed by ``event``.
- `settings.py`: Instance-wide assistant connection and curated-model schemas.
- `store.py`: Request and response bodies of the shared store API.
- `study.py`: The study's wire shapes: the verdict family, specs entries and the bundle contract.
- `turn.py`: Turn shapes the turn input carries in process, not a wire request.
- `usage.py`: Usage response schemas, money in integer micro-units of positive spend.
- `version.py`: Version response schemas
- `wallets.py`: Wallet schemas. Money is integer micro-units of the billing currency.

### src/pypsa_app/backend/services

Backend services, one package per domain.

- `models.py`: The model registry as the API serves it.
- `monitor_subjects.py`: The read other service domains use to mark monitored subjects, by subject id.
- `redis_admin.py`: Redis cache inspection and clearing for the admin routes.
- `runtime_settings.py`: The settings write service and the per-field view.
- `settings_page.py`: The generic settings page: every in-scope field with its resolved state.
- `version.py`: The bootstrap payload the frontend branches on.

### src/pypsa_app/backend/services/access

The one project-access ladder: policy, audit trail and resolution.

`policy.effective_role` resolves the role for a `(user, project)` pair in five steps. A non-`active` account holds nothing. An explicit `ProjectMember` row wins outright. Absent a row, an admin resolves to `owner` through the instance capability (`via_admin=True`). Absent both, `Project.instance_visible` opens `viewer` to every active user while `sharing_instance_visible_enabled` is on. Otherwise there is no role. Roles rank by `policy.ROLE_RANK` (`viewer < editor < owner`), and `policy.is_admin` is the one admin test, since instance administration is the `admin` role alone, separate from project roles. Nothing else computes a project role. 404 means the caller holds no role on the project at all, 403 a role that ranks below what the action demands.

`resolve.resolve_access` runs that ladder once into an `Access` and every service takes the value rather than re-deriving the role. The `api/deps.py` dependencies (`require_project`, `require_record`, `require_report`, `require_run`, `require_editable_session`, `resolve_body_project`) answer only whether the caller may see the object. They hand the route an `Access`, never a minimum role. `require_admin`, `admin_user` and `admin_backend` are the admin gate. Every service that writes opens with `require(access, role)`, so the 403 comes from the service, the same sentence over HTTP and from the assistant. `tests/backend/services/test_services_editor_gate.py` lists every service that takes an `Access` as gated or read-only and checks both against a write trace.

The assistant's `Access` is resolved fresh per tool call through `backend/agent/calls.py`, so a role revoked mid-turn takes effect on the next call.

`audit.audit_event` logs the project-scoped security events and `audit.audit_backend_event` the backend-scoped one. Six events are emitted. `member.added` comes from `members.add_member`, `member.role_changed` from `members.change_role`, `member.removed` from `members.remove_member`, `project.visibility_changed` from `project.update_project` (only when the flag flips), `admin.override` from `resolve.resolve_access`, and `backend.allowlist_changed` from `users.set_backend_allowlist` (only when the set changes). `runs/access.get_user_backends` is the single source of which compute backends a user may run against. `users.delete_user` refuses while the target is the sole owner of a project, counted by `_sole_owned_project_count`.

- `audit.py`: The one logger every client-relevant security event goes through.
- `policy.py`: Project-membership policy, who can do what on a project and why.
- `resolve.py`: The one project-access ladder, shared by routes, the worker and admin deletes.

### src/pypsa_app/backend/services/accounts

Accounts: authentication, user management and account emails.

- `auth.py`: Auth service: setup, register, login, sign-out, and password change.
- `email.py`: Email notification service using SMTP.
- `oidc_login.py`: The OIDC login as a service: begin at the IdP, complete into an active user.
- `password_login.py`: Whether password login is offered, an auth decision over the settings.
- `users.py`: Users service: admin list/stats/create/role/approve/reset/disable/enable/delete.

### src/pypsa_app/backend/services/agent

Agent-facing services: sessions, turns, reports, artifacts.

- `access.py`: The turn's own project access, resolved from its user rather than a request.
- `announce.py`: Session frames published from a fresh read, for writers outside the sink.
- `backends.py`: Register a `slurm-ssh` backend from an ssh alias, behind the chat `add_backend` tool.
- `chart_readback.py`: Read back a chart's definition: a chat chart, a board figure or a report chart.
- `exec_view.py`: The exec view a turn executes against.
- `feedback.py`: Feedback service: rate/clear a message, submit a report, list and hydrate.
- `files.py`: The agent's file door: implicit small reads and explicit fetches.
- `fork.py`: Branch a session at an earlier message into a new session on a copied project.
- `history.py`: Turn a session's message log into the model's history entries.
- `monitors.py`: The monitor state machine (arm, evaluate, fire, expire, clear, early wake).
- `outcomes.py`: Model-facing prose for a settled monitor, read from the database only.
- `results.py`: Result shapes the agent's session actions and tools return.
- `resume.py`: Deliver settled monitors into their session: the ``delivery`` job and the fold.
- `run_view.py`: Project-scoped run view for the assistant: status, live jobs, console tail.
- `session.py`: Agent session lifecycle outside the routes, so the project cascade can reuse it.
- `session_log.py`: Session-keyed frame log with memory and Redis stream implementations.
- `session_stream.py`: The viewer's SSE stream, read from the session log.
- `session_view.py`: Session and message responses: the ORM rows plus what only a query knows.
- `skills.py`: The session's loaded-skill set: written when a turn persists or a study closes.
- `status.py`: The one writer moving an agent message off an open status.
- `titles.py`: The chat record's titling: the plan a turn carries, the derived and generated titles and their guards.
- `turn_actions.py`: What a turn's tools do to the session's project, as services over its ``Access``.
- `turn_begin.py`: The worker's claim of a turn: validate the row, resolve access, build the input.
- `turn_input.py`: The turn's input, assembled from its assistant message row alone.
- `turn_open.py`: The shared turn-opening core, and the interactive chat opener built on it.
- `turn_sink.py`: The in-process half of a turn, with its sink, signals and terminal writes.
- `versions.py`: The active thread of a session and the versions of its last reply.

### src/pypsa_app/backend/services/boards

Boards: the figures shown for a record, from the catalogue and stored entries.

- `compare.py`: The members of a run's comparison: which records, how named and in what order.
- `merge.py`: The board merge: catalogue entries and stored rows to the figures shown.
- `rows.py`: Board row operations that need nothing beyond the table.
- `service.py`: The boards service: read a board, place charts on it, remove and restore entries.

### src/pypsa_app/backend/services/charts

Charts as definitions (source, form, query, networks), rendered to typed payloads that the client compiles and draws.

A payload is typed data, never an ECharts option. `ChartDefinition` validators read the values given, never `model_fields_set`. The committed gallery (`make chart-gallery`) is the render proof.

- `aggregate.py`: One statistics query over one network, collapsed onto two grouping columns.
- `bind.py`: What a chart definition is bound to, and the one version that keys its render.
- `cache.py`: The chart render cache: an in-process LRU in front of the Redis layer.
- `carriers.py`: Carrier colours and nice names as the records declare them.
- `catalogue.py`: The chart catalogue: which charts a record's profile can draw, and how.
- `compare_catalogue.py`: The compare catalogue: which charts a set of members can draw side by side.
- `currency.py`: Lettering a chart's money unit with the records' currency.
- `definition.py`: A chart definition: the one validation point for a `ChartDefinition`.
- `encoding.py`: Which frame column goes where: the one rule behind every generic chart, and the frame as the table payload.
- `limits.py`: The most rows a chart's statistics result may have before it must be narrowed, and the most panels a facet may draw.
- `lint.py`: What a payload draws, one helper per data kind, for the sources' `lint` hooks.
- `notes.py`: Carrier references in chart notes: raw ids the client labels with its own names.
- `presets.py`: Named chart presets the assistant's knowledge topics cite by id.
- `profile.py`: The record profile: what a record holds, composed from `recordstats` reads.
- `quantity.py`: Chart quantities as text, the Python mirror of `charts/format.ts`.
- `registry.py`: The source registry: the one render entry point for a definition.
- `render.py`: Rendering a chart definition: records from its networks, through the cache, flattened into the response with its title, directive and lint.
- `sample.py`: A capped sample of the rows a chart drew, one flat table per data kind.
- `sectors.py`: The sector a carrier belongs to, read off its name, and the sector order.
- `source.py`: The protocol every chart source satisfies.
- `titles.py`: A chart's default title, derived from its definition.

### src/pypsa_app/backend/services/charts/inputs

The file-bound chart sources, their readers, window and describe.

- `describe.py`: What an input file holds, read cheaply so a chart can be drawn from it.
- `geometry.py`: The `geometry` source: vector features drawn as polygons, points or lines.
- `grid.py`: The `grid` source: a gridded NetCDF variable drawn as cells.
- `kinds.py`: The file suffixes the chart inputs recognise, shared by describe and the sources.
- `readers.py`: Readers of a run's input files: NetCDF, vector files and CSV tables.
- `table.py`: The `table` source: a CSV or NetCDF input file as a cartesian table.
- `window.py`: The window of a file-bound figure: its frame, mask and context shapes.

### src/pypsa_app/backend/services/charts/sources

Sources: one module per record-bound chart source, each exposing a `SOURCE` instance that returns a `ChartPayload`.

- `attribute.py`: The `attribute` source: any component attribute, over its members or over time.
- `capacity_map.py`: The `capacity_map` source: capacity by carrier as a pie at every bus.
- `compare.py`: The `compare` source: one metric across two to twelve members, as a table.
- `compare_measure.py`: Measuring one member of a comparison as rows of carrier, bus carrier and sector.
- `compare_scorecard.py`: The scorecard of a comparison: eight fixed indicators down, the members across.
- `conversion_graph.py`: The `conversion_graph` source: what converts into what, by carrier.
- `cost_treemap.py`: The `cost_treemap` source: system cost by bus carrier, then carrier.
- `dispatch.py`: The `dispatch` source: one carrier's storage or generator power over time.
- `sankey.py`: The `sankey` source: a network's energy balance as flows between carriers.
- `sector_layout.py`: The two-pass layout of a conversion graph that spans several sectors.
- `statistics.py`: The `statistics` source: any statistics query, as a table in one of six forms.

### src/pypsa_app/backend/services/execution

The one `LocalExec` the app builds in local mode.

- `local.py`: The one `LocalExec` the app builds in local mode from its settings.

### src/pypsa_app/backend/services/llm

The model connection and the curated catalogue, off the turn hot path.

Layers, top-down: `connection` over `catalogue` over `probe`.

- `catalogue.py`: The curated model catalogue, one `agent_models` row per enabled model.
- `connection.py`: Resolve the instance's chat connection and serve the settings page.
- `probe.py`: The httpx calls to the model endpoints. No database, no rows.

### src/pypsa_app/backend/services/map

The map section: what is map-specific and nothing shared.

Nothing here is per-metric. A new engine metric reaches the map without a change to this package.

- `carriers.py`: The bus carrier a map request resolves to and its transmission carriers.
- `catalog.py`: The map's source catalog, the attributes a component type can be drawn by.
- `geo.py`: The map's payload, one bus carrier's locations, branches, units and conversions.
- `snapshots.py`: The whole snapshot axis the map's time strip scrubs over.
- `values.py`: One map source's numbers: a statistic (`s:<metric>`) or an attribute.

### src/pypsa_app/backend/services/metering

Usage metering, the ledger, its queries and the unit prices.

- `compute.py`: Run compute samples as ledger rows.
- `exec_calls.py`: The exec-call meter, one ledger row per tool call or dry run on the exec host.
- `ledger.py`: Writing and reading the usage ledger.
- `llm.py`: The LLM meter, an HTTP transport under the model that writes one ledger row per chat completion request, and adds its tokens to the turn's message row.
- `prices.py`: Unit prices from the billing settings, in micro-units of the billing currency.
- `queries.py`: Month, source and user queries over the ledger.
- `views.py`: Assemble the usage API responses from the ledger queries.
- `wallets.py`: Wallets, monthly top-ups and the budget gate over the ledger balance.

### src/pypsa_app/backend/services/networks

Network import, loading, and promotion.

- `export.py`: Exporting a network record back to a netCDF file on demand.
- `info.py`: A network record's headline facts: axes, component counts, `n.meta` and facets.
- `ingest.py`: Staging a network upload for the `reconcile` job.
- `reconcile.py`: The reconcile job body, every network file write the lifecycle makes.
- `records.py`: One network record: its detail, its path lookup and its deletion.
- `scan.py`: The network listing, a pure scan of the workdir, the verdict rows and the staging.
- `tables.py`: Paged reads of a component's static table, for the network component route.
- `verdicts.py`: The verdict rows: why a source file is not listed as converting.

### src/pypsa_app/backend/services/projects

Project lifecycle: listing, creation, deletion, membership, workflow and the local-mode doors.

- `delete.py`: Project deletion: flag live work, release runs, one row delete, then files.
- `file_state.py`: Where one path stands at the door.
- `files.py`: The door to a project's files that may live only on a compute backend.
- `fill.py`: The one fetch engine and its background driver, the fill.
- `fork.py`: Copy a project for a session fork: database rows, then the working directory.
- `listing.py`: Project listing: the member page and the admin page.
- `local.py`: The local-mode doors: adopt a directory or open one network file as a project.
- `members.py`: Project-membership service: add, promote/demote, remove and search members.
- `project.py`: Project creation, update and the response shapes a route returns.
- `publish.py`: The hub as a publishing site: request rows, an in-process store, one publish.
- `workdir.py`: A project's workdir over HTTP: the listing, one file, and an upload.
- `workflow.py`: The workflow clone, the ground truth a project's runs execute from.

### src/pypsa_app/backend/services/reports

Reports: the report document and the one lock on its row.

- `document.py`: The report document: its row, its lock and its responses.

### src/pypsa_app/backend/services/runs

Run lifecycle: dispatch, control, reconciliation, storage, compute backends.

- `access.py`: Which compute backends a user may run on, and which one a run request picks.
- `backend_sync.py`: Sync the configured backends (the backends file and the local sentinel) into `ComputeBackendRow`s.
- `backends_file.py`: Parses `BACKENDS_FILE` (backends.yaml) into typed backend specs.
- `budget.py`: Cancelling a user's runs when their hard wallet is overdrawn.
- `callback.py`: Notifying an external system that a run changed status.
- `cause.py`: Cause extraction and classification for a failed job.
- `config_deviations.py`: Which knobs a config changes against the workflow default, as a semantic diff.
- `config_snapshot.py`: Capture the config file a run launched with, as a text snapshot.
- `control.py`: Cancel and delete for a run.
- `dispatch.py`: Dispatching a new run: a QUEUED row and its job, local or HPC alike.
- `evidence.py`: Renders, recognises and writes a failed job's stored evidence.
- `exec_host.py`: Probe and boot-time verification of the exec host.
- `failures.py`: Summarises a failed run's jobs for the assistant.
- `job_logs.py`: Enrich failed job rows with the tail of the logs their rule wrote.
- `live.py`: The run guard: a project's live run and the workdir-write refusal.
- `logs.py`: Console-tail generators over a run's app-side log (``services/runs/storage.py``).
- `queries.py`: Run listing/filtering, shared by the resource and admin routes.
- `reconcile.py`: The stuck-run sweep, the net for runs no worker will settle.
- `record.py`: Projects the backend's event stream onto ``run_jobs`` rows.
- `status.py`: Run status writes: the guarded ``transition`` and backend status application.
- `storage.py`: App-side per-run console log storage under ``settings.runs_path``.
- `tokens.py`: Per-run bearer tokens for the store plugin, minted at submit.

### src/pypsa_app/backend/services/runs/compute

`ComputeBackend` is the seam between run orchestration and where a job runs.

The protocol's vocabulary is runner's own pydantic models (`JobCreate`, `JobStatusResponse`, `TailResponse`) and its `Stream` literal, so a caller (the run flow, later phases) speaks one language regardless of which backend answers. `services/runs/compute/adapter.py`'s `ComputeAdapter` is the one implementation. It wraps three surfaces: a `JobSurface` (the in-process `runner.backend.ShellBackend`, or the exec-host client), a `Mirror` for the workdir's path and output verbs (`compute/mirror.py`'s `HubMirror` for the `local` sentinel backend, or the `SlurmSshTransport` for a `slurm-ssh` one), and the transport underneath the shell. `compute_backend_for` is the one place a `ComputeBackendRow` becomes one of them.

- `adapter.py`: `ComputeBackend` over any `JobSurface` plus a `Mirror`.
- `mirror.py`: `Mirror` is how a backend's workdir reaches the hub after a run.

### src/pypsa_app/backend/services/store

The shared content store: pointers into the bucket and upload negotiation.

- `access.py`: The bucket as the store services see it.
- `index.py`: Index objects the hub writes into the bucket next to the database rows.
- `pointers.py`: Store pointers: the name to blob mapping behind the plugin's lookups.
- `snapshots.py`: Snapshots: versioned file sets of a project's workdir, held as pointer rows.
- `uploads.py`: Upload negotiation: presigned PUTs bound to the claimed sha256.

### src/pypsa_app/backend/services/study

The study: pure checks over its specs and bundle, and the services that call them.

- `asks.py`: Scoping-question batches: the rules a batch must meet, and its placement.
- `bundle.py`: The bundle gate's pure merge: cross-field, config-static and citation checks.
- `edit.py`: Writes to the open study: settling specs, the bundle draft, and the checks.
- `gate.py`: The one gate behind `write_bundle`, `check_study` and `submit_bundle`.
- `lifecycle.py`: A study's row lifecycle: open with the skill load, closed on a result run.
- `review.py`: The bundle review's storage and the submit gate's check of it.
- `run_spec.py`: A bundle run's spec: the base config with the changes folded on, the targets and the verify networks.
- `settle.py`: Settling a study run: a terminal status mapped to a verdict on its `StudyRun` row.
- `specs.py`: The specs contract: settled study framing as typed keys, value plus a one-line why.
- `stage.py`: Where a study stands, read off its row.
- `submit.py`: Turning a gated bundle into a normal app run.
- `topics.py`: The general study topics, as the new-chat hero tiles.
- `view.py`: The open study as the chat pane reads it.

### src/pypsa_app/backend/services/study/checks

The bundle checks: config-static, citations and cross-field, pure functions.

- `citations.py`: Citation checks: does each change's `justified_by` resolve?
- `config_static.py`: The config-static check: does a bundle's config surface exist, type-check, and get read by the model?
- `cross_field.py`: Bundle checks a type system cannot express: rungs and the trigger chain.

### src/pypsa_app/backend/utils

- `errors.py`: Error sanitization for client-facing job failures.
- `hdf5.py`: The process-wide reentrant lock around every HDF5 read, which is not thread-safe.
- `serializers.py`: Serialization utilities for converting data structures to JSON
- `uploads.py`: Streaming an incoming file to disk under a size limit.
- `validation.py`: Input validation utilities (paths, URLs) to prevent traversal and SSRF.

### src/pypsa_app/backend/workdir

The one package that names the project root, the containment guard and the layout.

Callers may use a path it returned but never join into the layout or restate its names, which `tests/structure/test_layering.py` enforces. The agent layer may not import it (#297). `workdir.git` is the one module that shells out to git.

The app hands the runner and the agent the resolved absolute path (`workdir_path` on the runner's spec, `ProjectDirInfo.workdir` on the agent's side), and neither derives a project directory from an id. The runner and the exec host build control dirs under their own `APP_DIR` contract, so two containment guards exist by design, the app's in `workdir.tree` and the runner's.

Model-authored file writes take `services/projects/workdir.write_workdir_file` under the editor gate, `resolve_visible` and the refusal while a run is live in the workdir. A command's inputs travel as the call's `stdin` and do not touch the checkout. Calls never write through a separate funnel. Under `microvm` the VM mount table is the write policy, so a path it refuses is a path the VM cannot write. Under `unsafe-process` a live run in the workdir makes every call refuse. The app-side writers (reports, the study row, study closing) are services the agent calls with the turn's `Access`, and each opens with a role check.

A git-excluded `.pypsa-app/` inside the workdir holds `.pypsa-app/project.json` and `sessions/<sid>/runs/<run_id>/config.yaml`, the one session file snakemake reads. Only this package names its layout. The database holds every fact the app coordinates on, and the workdir holds only what another party reads as a file. For a provisioned project the `.pypsa-app/` container is created eagerly at project creation, and the session dir at session creation. The workflow checkout is cloned lazily (`clone_workflow`, an init+fetch into the pre-existing container), and only runs and config writes gate on it via `has_workflow`, never study ops. The study lives in rows (`Study`, `StudyRun`), as do reports, so the study tools work before any workflow clone. Listings and file resolution hide every dot-prefixed segment.

- `git.py`: Read-only git access to a project's workflow clone.
- `layout.py`: The workflow's declared layout: a root ``workdir-layout.yaml`` (``pull``, ``keep``).
- `manifest.py`: The per-project manifest of backend-only files and the walk for store links.
- `networks.py`: Records and the sources they convert from, as the workdir holds them.
- `paths.py`: The project root, the app-owned dir and the files the app keeps under it.
- `record.py`: The app's write-side door to `datarecord`.
- `tree.py`: The visible workdir: listing, resolution and writes under the containment guard.
- `uploads.py`: Uploads: the staging of a received file and its placement beside its record.

### src/pypsa_app/backend/workflows

Workflow profiles (per-model data: repo, pin, config layout, run templates) and the config dict helpers in `config` that read and merge their configs.

- `config.py`: Dict helpers for workflow configs: merge, dotted get/set, first-present file.
- `profile.py`: Workflow profiles from the manifests of the registry, the only place a model id maps to a repo.
- `selection.py`: Which workflow repo, ref and registry model a clone request resolves to.

### src/pypsa_app/worker

The worker: claims jobs from the ``jobs`` table and runs each in a child process.

``loop`` is the claim, lease and supervision loop, ``child`` the per-job process entry, ``__main__`` the server-mode service.

- `__main__.py`: The server-mode worker service: ``python -m pypsa_app.worker``.
- `child.py`: The per-job child process, ``python -m pypsa_app.worker.child <kind> <ref_id>``.
- `host.py`: The one place a `Worker` is built from settings, for the api and the service.
- `loop.py`: The worker loop that claims jobs, runs each in a child process or in-loop task and keeps the leases alive.
- `reaper.py`: The reaper: settle rows whose owner stopped renewing, prune finished jobs.
- `scope.py`: The scope every job entry point runs inside.
- `tick.py`: The periodic tick: reap and prune, sweep stuck runs, evaluate monitors.
- `timing.py`: The worker's and the run job's clocks and intervals as one value.

### src/pypsa_app/worker/jobs

The job kinds a worker runs, as one table.

A job kind counts under the cap of its carrier, the capacity it rides on.

- `attempts.py`: The attempts count of a kind's open job row, shared by the child entries.
- `clone.py`: The `clone` job entry: one project's workflow clone, settled on the project row.
- `delivery.py`: The `delivery` job: the in-loop runner that wakes a session on its monitors.
- `fill.py`: The `fill` job entry: one fills row run through the fetch engine.
- `proposal.py`: The `proposal` job entry: re-deliver a cluster run's undelivered proposal.
- `publish.py`: The `publish` job entry: snapshot a project until no request is left.
- `reconcile.py`: The `reconcile` job entry: one project's network lifecycle pass.
- `run.py`: The body of a claimed ``run`` job, local or HPC alike.
- `settle.py`: The body of a claimed ``settle`` job, writing a study run's verdict.
- `turn.py`: The `turn` job: the in-loop runner that drives one assistant turn.

## src/knowledge

### src/knowledge

The knowledge reader: cards and policy tables as a pure function of a root.

`Registry.open(root).knowledge(model_id)` and `Policy.open(root)` are the only availability checks and return bound handles over the knowledge tree. The package never imports the app, so the tree's format has one owner.

- `cards.py`: Typed reader for the assistant's knowledge cards.
- `errors.py`: The knowledge package's one error.
- `gold.py`: Gold cases: questions with the cards, facts and queries a good answer rests on.
- `gold_set.py`: Gold case validation and the JSON export the retrieval bench reads.
- `manifest.py`: One `models/<id>/model.yaml`, strict and schema-checked.
- `policy.py`: Query the assistant's policy registry, the installed `policy-registry` tables.
- `quantities.py`: Quantities: the model-free vocabulary of what an answer needs, and per model the recipe that reads each one from its solved files.
- `registry.py`: Every `models/*/model.yaml` under a root, validated.
- `runs.py`: Configs and runs of a model: the setups it was run with and their solved files.
- `schema.py`: JSON Schemas of the cards, manifest and gold files, for editors.

## src/runner

### src/runner

runner - a toolkit for running workflow jobs in processes and microVMs.

VM host checks, guest image resolution, the batch wrapper script, the logger plugin, the control-file layout, and the process and microVM runtimes a compute backend builds `ShellBackend` from.

- `backend.py`: `ShellBackend`, runner's whole orchestration, over a `Transport`.
- `config.py`: runner's one config model.
- `contentstore.py`: Content-addressed file store: objects keyed by the SHA-256 of their bytes.
- `control.py`: The control-directory path contract every run's files live under.
- `envstore.py`: One shared pixi environment per lock hash, installed once under an `flock`.
- `errors.py`: The errors runner raises to the app and over the exec-host wire.
- `events.py`: Parse the JSONL event stream the logger plugin writes.
- `git.py`: Git hardening for every git call that touches a workdir.
- `local.py`: `LocalExec`, the one local executor: runs and tool calls share it.
- `mirrorfiles.py`: What the mirror's `index` lists and what `fetch` takes and answers.
- `models.py`: Pydantic models for a job's request and status shapes.
- `pixi.py`: The pixi version the app pins, where its release assets are downloaded from, and the lock hash that identifies an installed environment.
- `protocols.py`: The job surface a compute backend drives, SDK-free.
- `runstate.py`: A run's state from the facts probed in its control directory.
- `sitetier.py`: Snakemake's between-workflow cache layout, built into the wrapper script.
- `snakemake_args.py`: The one owner of snakemake CLI semantics: parse, merge and render the sticky last-flag-wins flag family, refuse the denied flags everywhere and the app-owned reserved flags at the client boundary.
- `transport.py`: The abstract execution boundary every runner command runs through.
- `wrapper.py`: The bash wrapper script that launches one Snakemake run.

### src/runner/calls

runner's per-call execution shape: ephemeral, one call, one executor.

The counterpart of the per-job transports (`runner.transports`): one command or script runs under an `Executor` built by `runner.calls.runtime`, with no state surviving the call.

- `budget.py`: Per-turn exec budget: `BudgetedExecutor` caps calls, time and output of one turn.
- `call.py`: One per-call request, `Call`, and its result, `ExecResult`.
- `executor.py`: Command execution seam for per-call execution.
- `locks.py`: The per-host table of workdir locks.
- `policy.py`: The mount policy of a per-call request.
- `runtime.py`: The host-side tool-call runtime: `start`, `stop`, `health` and `surface`.

### src/runner/exechost

The exec-host process, serving runner's job and call surfaces over HTTP.

Only this process holds `/dev/kvm`.

- `__main__.py`: Serve the exec-host app with uvicorn.
- `app.py`: The exec-host FastAPI app, `JobSurface` on `/jobs` and `ExecRuntime` on `/calls`.
- `auth.py`: Bearer-secret auth and the runtime guard for every exec-host route but `/health`.
- `client.py`: HTTP client for the exec host: a `JobSurface`, an `Executor` and an `EnvSurface`.
- `settings.py`: The exec host's own environment configuration.
- `wire.py`: The exec host's wire models and its one exception-to-status table.

### src/runner/plugin

The standalone logger plugin's source files, as package data.

`runner.events` imports the package's `events.py`, which runs the handler `__init__`, so `snakemake-interface-logger-plugins` is a core dependency. Snakemake itself loads the deployed copy under the workflow's pixi environment, as a package because `snakemake_interface_common` skips flat modules on `PYTHONPATH`.

### src/runner/plugin/pypsa_app_snapshot

Walk, publish and materialise a project's workdir as a versioned snapshot.

Standard library only, so it can ship beside the plugins. Do not import `pypsa_app` or `runner` here; modules import each other relatively.

- `__main__.py`: `python -m pypsa_app_snapshot materialise|propose|deliver`.
- `client.py`: The store contract of the snapshot library and its HTTP implementation.
- `gitbundle.py`: The workdir's git state as one bundle, and its restoration from one.
- `guest_stat.py`: Decode guest-written pseudo-symlinks, regular files carrying the `user.msb.override_stat` xattr.
- `materialise.py`: Rebuild a workdir from a snapshot, linking blobs into a shared tier.
- `publish.py`: Publish a workdir as the next snapshot version.
- `rules.py`: Which paths a snapshot leaves out and which materialise copies rather than links.
- `site.py`: The cluster-side steps around a run: materialise, propose and deliver.
- `walk.py`: List a workdir as snapshot rows, rehashing only what changed since the last walk.

### src/runner/plugin/snakemake_logger_plugin_pypsa_app

Standalone Snakemake logger plugin, turns log records into JSONL events.

This module is copied into a run's control directory and imported by Snakemake itself, running under the workflow's pixi environment rather than the app's own interpreter, so it must stay importable on Python >= 3.12 with nothing beyond the standard library and `snakemake_interface_logger_plugins` on the path. Do not import `pypsa_app`, `runner` or anything else from this file.

Snakemake derives the plugin name from the module name (the `snakemake_logger_plugin_` prefix stripped, underscores turned to dashes), so this file registers as `pypsa-app` and its CLI flags are `--logger pypsa-app --logger-pypsa-app-events <path>`.

- `events.py`: The run telemetry's wire schema: one frozen dataclass per event kind.

### src/runner/plugin/snakemake_storage_plugin_pypsa_app

Standalone Snakemake storage plugin serving the output cache from a shared store.

This module is copied into a run's control directory and imported by Snakemake itself, running under the workflow's pixi environment, so it must stay importable on Python >= 3.12 with nothing beyond the standard library and the Snakemake interface packages. Do not import `pypsa_app` or `runner` here.

Snakemake derives the plugin name from the module name, so this registers as `pypsa-app` and claims `pypsa-app://`. Its flags are `--storage-pypsa-app-root` and `--storage-pypsa-app-token`.

With a host in the query (`pypsa-app://<host>/<key><ext>`) a local miss falls back to the shared store over HTTP (see `remote.py`) and a store publishes to it when a run token is set. Under `root` the layout matches the cluster dedup pass: blobs at `objects/<aa>/<sha256>` (0444), a pointer per key at `index/<key><ext>` holding `<sha256> <size>\n`, a pointer tree `index/<key><ext>/<relpath>` for a directory output, scratch in `tmp/`. An output is a symlink straight to the blob.

- `remote.py`: Client for the app's shared store API, standard library only.

### src/runner/transports

Transport implementations, local files and process execution exposed eagerly.

The microVM transport lives in `runner.vm`, outside this package, so importing this package never loads the microVM SDK.

- `cache_dedup.py`: The cluster dedup pass over Snakemake's output cache, one shell run per collect.
- `local_files.py`: Host-side files, commands and the launch window shared by local transports.
- `mirror_hashes.py`: Which tier serves a mirror file's hash: blob, pointer, memo, then `sha256sum`.
- `process.py`: Transport that runs commands and touches files on the local machine.
- `sacct.py`: Parse `sacct -P` output into the run's cumulative `UsageSample`s.
- `slurm_envs.py`: `RemoteEnvStore`: the cluster pixi envs, installed over a `SlurmSshTransport`.
- `slurm_ssh.py`: `SlurmSshTransport`: a slurm-ssh login node as a runner `Transport`.
- `ssh.py`: `SshSession`: one ControlMaster ssh connection to a slurm-ssh login node.

### src/runner/vm

The microVM substrate, the one package importing `microsandbox`.

Consumers drive `Vm` handles and never name `Sandbox`. One `VmHost` per exec host hands out `Vm` handles sized by `VmSpec`, all counted by one `VmCap`. Only `runner.exechost.app` and `runner.exechost.settings` import this package.

- `executor.py`: The microVM call runtime: `ExecRuntime` and `Executor` over a `VmHost`.
- `handle.py`: `Vm` and `VmExec`, the handles `VmHost` hands out.
- `host.py`: The VM host: host checks, labels and kinds, the one slot cap, `VmHost`.
- `image.py`: Guest image resolution and the boot probe, over the microsandbox SDK.
- `mounts.py`: The guest env dicts, mount constructors and per-job-class mount tables.
- `spec.py`: The one sizing table, what each of the four job classes boots.
- `stream.py`: The microVM exec event pump, draining a `VmExec`'s events into buffers or a line queue.
- `transport.py`: Transport that runs each job's wrapper as a named, detached microVM.
- `views.py`: Per-project view directories over the roots the workdir links into.

## src/recordstats

### src/recordstats

Statistics over stored network records, free of the app and any web stack.

The read side of a stored record. `open_record` hands out a cached `RecordReader`: one DuckDB cursor over the record's views, with typed reads for attributes, the snapshot axis and static tables. `compute_statistics` runs a `StatisticsQuery` over the same reader. Nothing here writes a record or touches a database other than the record's own. SQL text lives only inside this package.

Import from `recordstats`, not from its submodules. Names load on first use, so a caller that only needs the parameter models does not pull in pandas, DuckDB or pypsa.

- `aggregate.py`: Time and group aggregation, all in DuckDB.
- `assets.py`: The asset-port layer: one row per (component, scenario, name, port).
- `attributes.py`: Resolving and reading one attribute of a component type.
- `axis.py`: The snapshot axis of a flat record: its horizon, steps and weights.
- `buses.py`: The bus placement rule shared by the map and the capacity chart.
- `cache.py`: The process-wide cache of opened records behind `open_record`.
- `capacity.py`: Installed, optimal and expanded capacity.
- `composition.py`: Typed facts about what a record is made of, for the chart catalogue.
- `costs.py`: The cost metrics: capex, installed and expanded capex, overnight cost, fom, opex.
- `emissions.py`: The `emissions` metric: tonnes of CO2 emitted (positive) or removed (negative).
- `engine.py`: The statistics engine: one query in, one tidy frame out.
- `errors.py`: The exceptions `recordstats` raises, plain exceptions with no HTTP status.
- `groupers.py`: The groupers a statistic can group by, as SQL over the asset-port rows.
- `market.py`: Market metrics: revenue, market value and bus prices.
- `operation.py`: Energy and operation metrics: balance, supply, withdrawal, transmission, curtailment and capacity factor.
- `query.py`: The one query model every statistics consumer passes, and its validation.
- `reader.py`: One reader of a stored record: a DuckDB cursor over a shared `RecordViews`.
- `record.py`: Opening a stored network record for lazy reads.
- `time.py`: The step and window machinery the statistics engine buckets time with.
- `views.py`: The per-record view registry, one `RecordViews` per opened record.
- `vocabulary.py`: The statistics vocabulary callers and the engine share.

## frontend/app/src/features

- `admin`: The admin domain's public surface is the page and the assistant model panel (also mounted by the Settings dialog in local mode). The admin dialogs and confirm stay off this barrel, reached through shell/AppDialogs.tsx's dynamic import().
- `assistant`: `NewChatComposer` is not re-exported: both its callers, `Landing` and the panel, live in this feature.
- `auth`: The auth domain's public surface is the three unauthenticated pages the router mounts.
- `boards`: The boards feature: a scope's figures as a view, and the door that focuses one of them.
- `charts`: The chart feature: `ChartView` posts a definition to the stateless render route and compiles the typed payload into an ECharts option; `ChartPill` and `ChartFrame` wrap it for a report node or chat part.
- `feedback`: The feedback domain's public surface: the turn thumbs, embedded in ChatMessage's action row, and the admin Feedback tab, embedded in AdminPage like every other resource tab. The Send-feedback dialog is reached only through the shell's own dynamic import() instead, so that lazy chunk keeps splitting.
- `instance-settings`: The instance settings page, one component mounted by the admin page and the settings dialog.
- `map`: The map feature: the project Map tab's explorer kind, the stage, the "Open on map" dialog and the input-layer scene converter. This barrel exports the kind, `AddToMap`, `OpenOnMap` and `MapActions`. The stage, the dialog and the scene stay out of it so maplibre stays out of the eager chunks.
- `projects`: The projects domain's public surface is the routed list page, the workdir tree, and the new-project hook. The project dialogs and the shell's project confirm stay off this barrel, reached only through the shell's own dynamic import() (shell/AppDialogs.tsx), so that lazy chunk keeps splitting.
- `reports`: The reports domain's public surface is the tab. The shell's report confirms stay off this barrel, reached only through shell/AppDialogs.tsx's own dynamic import(), so that lazy chunk keeps splitting.
- `runs`: The runs domain's public surface is the chip other domains embed and run-completion notices. RunPage and the shell's run confirms stay off this barrel, reached only through their own dynamic import() so those lazy chunks keep splitting (RunPage is the run tab's content).
- `settings`: The settings domain's public surface is its section registry. The dialog stays off this barrel, reached through shell/AppDialogs.tsx's dynamic import().
- `usage`: The usage feature shared by the Settings section, sidebar cue and admin tab.
