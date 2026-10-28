# Architecture

Generated from module docstrings and feature-barrel comments; regenerate with `uv run python scripts/generate_architecture_docs.py`.

## Import contracts

### backend-layers

- Type: `layers`
- Layers, highest first:
  1. `pypsa_app.backend.api : pypsa_app.backend.agent`
  2. `pypsa_app.backend.services : pypsa_app.backend.tasks`
  3. `pypsa_app.backend.kernel : pypsa_app.backend.schemas`
  4. `pypsa_app.backend.observability : pypsa_app.backend.process : pypsa_app.backend.utils`
- Ignored imports:
  - `pypsa_app.backend.services.agent.session -> pypsa_app.backend.agent.study_types`
  - `pypsa_app.backend.services.agent.knowledge_docs -> pypsa_app.backend.agent.deps`
  - `pypsa_app.backend.services.agent.knowledge_docs -> pypsa_app.backend.agent.inventory`
  - `pypsa_app.backend.services.agent.knowledge_docs -> pypsa_app.backend.agent.nested_agents`
  - `pypsa_app.backend.services.agent.knowledge_docs -> pypsa_app.backend.agent.prompt`
  - `pypsa_app.backend.services.agent.knowledge_docs -> pypsa_app.backend.agent.registry`

### lower-layers-never-see-fastapi

- Type: `forbidden`
- Source: `pypsa_app.backend.services`, `pypsa_app.backend.tasks`, `pypsa_app.backend.filters`, `pypsa_app.backend.utils`, `pypsa_app.backend.observability`, `pypsa_app.backend.referee`, `pypsa_app.backend.process`
- Forbidden: `fastapi`, `pypsa_app.backend.api`

### settings-is-a-leaf

- Type: `forbidden`
- Source: `pypsa_app.backend.settings`, `pypsa_app.backend.workflows.profile`
- Forbidden: `pypsa_app.backend.*`
- Open surface: `pypsa_app.backend.__version__`, `pypsa_app.backend.agent`, `pypsa_app.backend.alembic`, `pypsa_app.backend.api`, `pypsa_app.backend.audit`, `pypsa_app.backend.auth`, `pypsa_app.backend.boot`, `pypsa_app.backend.cache`, `pypsa_app.backend.claims`, `pypsa_app.backend.database`, `pypsa_app.backend.errors`, `pypsa_app.backend.filters`, `pypsa_app.backend.jobs`, `pypsa_app.backend.jobs_nudge`, `pypsa_app.backend.kernel`, `pypsa_app.backend.liveness`, `pypsa_app.backend.main`, `pypsa_app.backend.migrations`, `pypsa_app.backend.models`, `pypsa_app.backend.observability`, `pypsa_app.backend.pagination`, `pypsa_app.backend.permissions`, `pypsa_app.backend.policy`, `pypsa_app.backend.process`, `pypsa_app.backend.ratelimit`, `pypsa_app.backend.referee`, `pypsa_app.backend.schemas`, `pypsa_app.backend.services`, `pypsa_app.backend.settings`, `pypsa_app.backend.spa`, `pypsa_app.backend.tasks`, `pypsa_app.backend.utils`, `pypsa_app.backend.workflows`
- Ignored imports:
  - `pypsa_app.backend.settings -> pypsa_app.backend.workflows.profile`

### schemas-are-pure

- Type: `forbidden`
- Source: `pypsa_app.backend.schemas`
- Forbidden: `pypsa_app.backend.services`, `pypsa_app.backend.tasks`, `pypsa_app.backend.api`, `pypsa_app.backend.kernel`, `pypsa_app.backend.auth`, `pypsa_app.backend.permissions`, `pypsa_app.backend.policy`, `pypsa_app.backend.settings`, `fastapi`

### routes-stay-thin

- Type: `forbidden`
- Source: `pypsa_app.backend.api.routes`
- Forbidden: `pypsa_app.backend.kernel`, `pypsa_app.backend.settings`, `pathlib`, `os`, `tempfile`
- Ignored imports:
  - `pypsa_app.backend.api.routes.auth_oidc -> pypsa_app.backend.settings`

### record-doors

- Type: `forbidden`
- Source: `pypsa_app`, `agent_contract`, `runner`
- Forbidden: `datarecord`
- Ignored imports:
  - `pypsa_app.backend.kernel.record -> datarecord`

### recordstats-standalone

- Type: `forbidden`
- Source: `recordstats`
- Forbidden: `pypsa_app`, `agent_contract`, `runner`, `fastapi`, `sqlalchemy`, `httpx`, `pydantic_ai`

### only-runner-imports-microsandbox

- Type: `forbidden`
- Source: `pypsa_app`
- Forbidden: `microsandbox`

### runner-standalone

- Type: `forbidden`
- Source: `runner`
- Forbidden: `pypsa_app`, `agent_contract`

### runner-toolkit

- Type: `forbidden`
- Source: `pypsa_app`, `agent_contract`
- Forbidden: `runner.backend`, `runner.transport`, `runner.transports`, `runner.config`, `runner.vmlifecycle`, `runner.vmguest`, `runner.vmimage`, `runner.percall.vm`, `runner.exechost.app`, `runner.exechost.settings`, `runner.exechost.__main__`
- Open surface: `runner.caching`, `runner.control`, `runner.events`, `runner.exechost`, `runner.models`, `runner.percall`, `runner.pixi`, `runner.plugin`, `runner.protocols`, `runner.settings`, `runner.snakemake_args`, `runner.vmhost`, `runner.wrapper`
- Ignored imports:
  - `pypsa_app.backend.services.runs.compute.local -> runner.backend`
  - `pypsa_app.backend.services.runs.compute.local -> runner.transport`
  - `pypsa_app.backend.services.runs.compute.local -> runner.config`

### agent-above-services

- Type: `forbidden`
- Source: `pypsa_app.backend.agent`
- Forbidden: `pypsa_app.backend.database`, `pypsa_app.backend.models`, `pypsa_app.backend.auth`, `pypsa_app.backend.kernel`, `pypsa_app.backend.process`
- Open surface: `pypsa_app.backend.__version__`, `pypsa_app.backend.agent`, `pypsa_app.backend.alembic`, `pypsa_app.backend.api`, `pypsa_app.backend.audit`, `pypsa_app.backend.boot`, `pypsa_app.backend.cache`, `pypsa_app.backend.claims`, `pypsa_app.backend.errors`, `pypsa_app.backend.filters`, `pypsa_app.backend.jobs`, `pypsa_app.backend.jobs_nudge`, `pypsa_app.backend.liveness`, `pypsa_app.backend.main`, `pypsa_app.backend.migrations`, `pypsa_app.backend.observability`, `pypsa_app.backend.pagination`, `pypsa_app.backend.permissions`, `pypsa_app.backend.policy`, `pypsa_app.backend.ratelimit`, `pypsa_app.backend.referee`, `pypsa_app.backend.schemas`, `pypsa_app.backend.services`, `pypsa_app.backend.settings`, `pypsa_app.backend.spa`, `pypsa_app.backend.tasks`, `pypsa_app.backend.utils`, `pypsa_app.backend.workflows`

### worker-above-backend

- Type: `forbidden`
- Source: `pypsa_app.worker`
- Forbidden: `fastapi`, `pypsa_app.backend.api`

### backend-never-imports-worker

- Type: `forbidden`
- Source: `pypsa_app.backend`
- Forbidden: `pypsa_app.worker`
- Open surface: `pypsa_app.backend`, `pypsa_app.cli`, `pypsa_app.scenarios`
- Ignored imports:
  - `pypsa_app.backend.boot -> pypsa_app.worker.loop`

### service-domains

- Type: `layers`
- Containers: `pypsa_app.backend.services`
- Layers, highest first:
  1. `projects | map`
  2. `charts`
  3. `datasets`
  4. `runs | networks | statistics`
- Ignored imports:
  - `pypsa_app.backend.tasks.run_job -> pypsa_app.backend.services.networks.store`
  - `pypsa_app.backend.services.networks.store -> pypsa_app.backend.tasks.annotations`

## src/pypsa_app

### src/pypsa_app

PyPSA App

- `cli.py`: Command-line interface for PyPSA App.

### src/pypsa_app/backend

- `__version__.py`: Package metadata from pyproject.toml
- `audit.py`: The one logger every client-relevant security event goes through.
- `boot.py`: The lifespan, what the process does between starting and stopping.
- `cache.py`: Redis cache infrastructure, decorator, and in-process network cache
- `claims.py`: Row claiming across api instances: the DB clock, SKIP LOCKED and advisory locks.
- `database.py`: The engine and session factory, built on first use rather than on import.
- `errors.py`: The one exception type every client-facing refusal is expressed through.
- `jobs.py`: Job primitives: enqueue, lease renewal, reclaim, release, done, cancel, pruning.
- `jobs_nudge.py`: Wakeup hints for the worker loop, sent when a commit enqueues a job.
- `liveness.py`: Which api instances are alive: registration, heartbeat and owner-gone checks.
- `main.py`: The ASGI application factory.
- `migrations.py`: Runtime Alembic operations: upgrade to head and guard the live schema.
- `models.py`: SQLAlchemy database models
- `pagination.py`: Pagination and sorting utilities for list endpoints, free of FastAPI imports.
- `permissions.py`: The instance-admin capability table.
- `policy.py`: Project-membership policy, who can do what on a project and why.
- `ratelimit.py`: Per route rate limiting, dependency-injected on top of the limits library.
- `settings.py`: Application configuration using environment variables
- `spa.py`: Serving the built frontend, its assets and the SPA fallback.

### src/pypsa_app/backend/agent

The assistant loop for pypsa-app.

- `artifact_tools.py`: Tools over the session's artifacts: the consultant's specs.yaml.
- `board_parts.py`: The chat parts a board change adds to the assistant message: one `chart-ref` card per entry, for the `show_plots` tool and the figure ranker alike (lkslab/pypsa-app#495, #496).
- `bundle_tools.py`: The submit_bundle and close_study tools, the turn's way to run a verified bundle and to end the study over its results.
- `calls.py`: How an agent tool reaches the app: a service call over the turn's own `Access`.
- `cell_job.py`: The worker's `cell_run` runner: claim the run row, run its cells, persist them.
- `chart_tools.py`: Chart tools: source discovery and chart creation over the app's chart services. A chart is a definition the app renders live, so neither tool needs an exec config, only a project.
- `check_tools.py`: The check_specs tool, a read-only self-check over specs.yaml.
- `compaction.py`: Context compaction: when a finished turn is too large, and the summary of it.
- `context.py`: Loader for the assistant's context tree, the markdown source of every instruction the model reads.
- `decide.py`: Structured decisions over a state: named questions in, typed answers out.
- `deps.py`: Per-turn dependencies threaded through the agent's tools.
- `diagnostician.py`: The diagnostician subagent: why a run failed, and a dry-run-checked config fix.
- `effects.py`: Tool effects declared at registration, carried on each `tool-result`.
- `events.py`: The turn event union and the node streamer that produces it.
- `exec_tools.py`: The exec tools' implementations, shared by the assistant and its subagents.
- `figures.py`: The figure ranker as a turn runs it: the decision call bound to the turn's roles, and the request a turn makes (lkslab/pypsa-app#495).
- `inventory.py`: The tool definitions a turn hands the model, listed for an observer.
- `knowledge_tools.py`: Retrieval tools over the assistant's knowledge base.
- `llm.py`: Build a PydanticAI model from the per-turn config.
- `loop.py`: Translate one PydanticAI run into typed wire events and sink signals.
- `nested_agents.py`: The subagents an observer can inspect, by name.
- `network_tools.py`: The main agent's plotting dispatch: put catalogue plots on a network's Results board (lkslab/pypsa-app#495).
- `policy_researcher.py`: The policy researcher: a nested agent that reads the policy registry.
- `policy_tools.py`: Policy registry tools over `agent.registry`, ported from zygon's registry.py.
- `project_dir.py`: Project-directory readiness: the exec/project prepare-gates and the path guards every project-scoped tool shares.
- `project_tools.py`: The project floor: networks, the workflow clone, files.
- `projections.py`: What of a knowledge card or a policy table the model is allowed to see.
- `prompt.py`: The instruction text a turn hands the model, composed from the context tree.
- `question_tools.py`: The consultant's question cards: `ask_user` puts one scoping question in the chat as a typed card the client renders (lkslab/pypsa-app, the interview widgets designed 2026-10-12); a turn may put up to `MAX_CARDS` of them, a batch the user answers together.
- `registry.py`: Query the assistant's policy registry, ported from zygon's registry.py.
- `results_analyst.py`: The results analyst: a nested agent that reads a settled scenario set's numbers.
- `run_tools.py`: The post-oracle results analysis, a nested `results_analyst` dispatch.
- `runner.py`: The Runner: a nested agent that writes bundle.yaml, the recipe a submission runs.
- `runner_tools.py`: The compile_bundle tool: the consultant's one way to get bundle.yaml written.
- `runners.py`: The agent's in-loop runners, keyed by the job kinds the worker claims for them.
- `runs_tools.py`: The `runs` toolset: `diagnose_run` over the diagnostician, plus the live-run tools `get_run_status` and `cancel_run`.
- `scope_tools.py`: The consultant's two research dispatches: scope a question, research policy.
- `scoper.py`: The scoper: a nested agent that reads the knowledge base for one question.
- `skill_tools.py`: The `load_skill` tool and the toolsets in effect for a turn's loaded skills.
- `study_types.py`: The study-type registry: the landing tiles a chat can be opened from.
- `subagent.py`: Run a dev nested agent inside an outer turn's tool call.
- `subagents.py`: Subagent definitions, the registry, and its boot-time check against the tree.
- `telemetry.py`: OpenTelemetry tracing for assistant turns, gated on the OTLP endpoint env var.
- `title.py`: One-shot title generator, for both a session and a project. User text plus assistant text in, a short title out, no tools and no conversation state carried across calls. `TitleRequest.kind` picks the instruction and the module-level `Agent` `generate_title` dispatches to: `"session"` (the default, `title_agent`, the context tree's `title` fragment) or `"project"` (`project_title_agent`, the `project-title` fragment).
- `tools.py`: The assistant agent: one pydantic-ai `Agent`, Bob's, its toolsets, its skills and its instructions.
- `toymodel_tools.py`: The playground's tools over the toy models in the knowledge base.
- `turn_job.py`: The worker's `turn` runner: claim the message row, run the turn, persist it.
- `workdir.py`: What the workdir and run tools do, behind the agents that call them.

### src/pypsa_app/backend/api

- `deps.py`: FastAPI dependencies
- `error_handlers.py`: The exception handlers every deployment answers errors through.
- `sse.py`: Response class for server-sent event streams.

### src/pypsa_app/backend/api/routes

- `auth.py`: Authentication routes: setup, register, login, logout, me, password change.
- `auth_oidc.py`: OIDC login/callback routes, the redirect dance and JIT-provisioning wiring.
- `boards.py`: A project's Project report, its chart ledgers and boards, and its planned run (lkslab/pypsa-app#495, #496).
- `charts.py`: Charts: stateless renders of an inline definition over a project's networks.
- `feedback.py`: User-facing feedback routes: rate/clear a message's thumb, submit a report.
- `project_members.py`: Project-membership routes: list, add, change role, remove, and search for a user to add. Mounted alongside `projects.router`, so the guard ladder and 404-before-403 semantics come from the same `require_project` dependency.
- `project_networks.py`: A project's networks: the listing, and every read keyed by record path.
- `projects.py`: Project routes. A project owns its contents, so deleting one takes them with it.
- `reports.py`: Report CRUD.
- `runs.py`: Workflow run routes.
- `settings.py`: The instance-wide assistant connections and the curated model catalogue.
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

Agent routes (chat sessions).

- `sessions.py`: Assistant chat sessions. Private to their creator, everyone else including admins gets 404 on the ordinary routes.

### src/pypsa_app/backend/api/utils

- `streaming.py`: Shared HTTP streaming helpers.

### src/pypsa_app/backend/auth

Authentication module

- `authenticate.py`: Identity resolution: session cookie and auth-disabled mode.
- `federation.py`: JIT provisioning of a local user from a validated OIDC identity.
- `oidc.py`: OIDC client adapter for discovery, PKCE code flow, and ID-token validation.
- `password.py`: Argon2id password hashing for internal accounts.
- `password_login.py`: Whether password login is offered, an auth decision over the runtime store.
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

- `bootstrap.py`: Process setup: logging and error tracking, once per process.
- `correlation.py`: Correlation ids threaded through a request, a worker job, or a task.
- `health.py`: Deep health checks, one verdict per dependency, computed at request time.
- `logging.py`: Log formatting for the `extra={...}` context, in text or one-JSON-line form.
- `tracking.py`: Sentry init, opt-in and off unless a DSN is configured.

### src/pypsa_app/backend/process

- `command.py`: The one place a one-shot subprocess runs from in the backend.

### src/pypsa_app/backend/referee

The referee: mechanical oracles that check an agent bundle, not model quality.

- `bundle.py`: The bundle contract: typed Python spec for zygon's contracts/BUNDLE.schema.yaml.
- `bundle_static.py`: Every static check a bundle passes before it runs, in one call.
- `citations.py`: Shared citation resolver: the referee's own allowed edge into `agent_contract`.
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
- `artifacts.py`: Schemas for the agent artifacts: specs.yaml, bundle.yaml, and the session's authored files.
- `auth.py`: Authentication request and response schemas
- `backend.py`: Backend schemas.
- `boards.py`: Board schemas: the chart ledger a project offers, the boards that hold the charts drawn for one scope, and the agent's request to put a ledger row on one (lkslab/pypsa-app#495, #496).
- `cache.py`: Cache response schemas
- `charts.py`: Chart schemas: the render request and response, and the chart wire types.
- `common.py`: Common response schemas shared across routes
- `decision.py`: The decision model's wire shapes: named questions in, typed answers out.
- `feedback.py`: Feedback request and response schemas: turn ratings and general reports.
- `network.py`: Network response schemas
- `project.py`: Project request and response schemas
- `report.py`: Report schemas: metadata in the row, the markdown body in a workdir file.
- `run.py`: Run response schemas
- `settings.py`: Instance-wide assistant connections and curated-model schemas.
- `statistics.py`: The statistics response, one tidy table.
- `task.py`: Task response schemas
- `turn.py`: Turn shapes shared by the turn input (services) and the agent's wire request.
- `turn_events.py`: The turn stream's wire vocabulary, one model per SSE event keyed by ``event``.
- `version.py`: Version response schemas

### src/pypsa_app/backend/services

Backend services: the root holds only `execution.py`, the rest live in packages.

- `redis_admin.py`: Redis cache inspection and clearing for the admin routes.
- `runtime_settings.py`: Generic global key-value settings store.
- `settings.py`: The assistant connections and model catalogue settings, as the API reports them.
- `version.py`: The bootstrap payload the frontend branches on.

### src/pypsa_app/backend/services/accounts

Accounts: authentication, user management and account emails.

- `auth.py`: Auth service: setup, register, login, sign-out, and password change.
- `email.py`: Email notification service using SMTP.
- `users.py`: Users service: admin list/stats/create/role/approve/reset/disable/enable/delete.

### src/pypsa_app/backend/services/agent

Agent-facing services: sessions, turns, reports, artifacts.

- `access.py`: The turn's own project access, resolved from its user rather than a request.
- `artifacts.py`: Artifact service: specs.yaml and bundle.yaml, both session-dir files.
- `backends.py`: Register a `slurm-ssh` backend from an ssh alias, behind the chat `add_backend` tool.
- `board_actions.py`: The agent's board actions: put ledger rows on their boards.
- `bundle.py`: Turning a verified bundle into the study's run: one submission, one DAG.
- `bundle_actions.py`: What a turn's bundle tools do to the session: stage, submit and preview its bundle.
- `errors.py`: Agent-session errors shared across modules.
- `feedback.py`: Feedback service: rate/clear a message, submit a report, list and hydrate.
- `handover.py`: The study's end: a passed submission's solved networks close the study.
- `history.py`: Turn a session's message log into the model's history entries.
- `jev.py`: The decision model over HTTP: OpenRouter's Jev, `POST .../alpha/decisions`.
- `knowledge_docs.py`: What a session's agent read beyond its files, served to an observer.
- `landing.py`: The landing state a session's turn starts from: its networks and specs.
- `llm.py`: The instance-wide assistant connections and the curated model catalogue.
- `model_profile.py`: Model execution profiles: what a bundle's run needs to invoke a model the way its Snakefile does, and the config layering the fold reproduces.
- `monitor_subjects.py`: The narrow read/revoke surface other service domains use on monitors, by subject id.
- `monitors.py`: The monitor state machine (arm, evaluate, expire, claim).
- `network_data.py`: Statistics over the project's networks for the agent's network analyst.
- `planned_run.py`: The scopes of the Inputs board: a study session's planned run and the run it becomes (lkslab/pypsa-app#496).
- `results.py`: Result shapes the agent's session actions and tools return.
- `resume.py`: Deliver a settled monitor's outcome into its session as a fresh turn.
- `retitle.py`: The api's half of titling: which plan, if any, a turn's request carries.
- `run_view.py`: Project-scoped run view for the assistant: status, live jobs, console tail.
- `session.py`: Agent session lifecycle outside the routes, so the project cascade can reuse it.
- `session_files.py`: Session files: what a session's agents author for the workflow to read.
- `session_view.py`: Session and message responses: the ORM rows plus what only a query knows.
- `skills.py`: The session's loaded-skill set: written when a turn persists or a study closes.
- `stage.py`: Where a session's study stands, read off its artifacts and runs.
- `staging.py`: The staged files a submission carries in its own directory.
- `status.py`: The one writer moving an agent message off an open status.
- `turn_actions.py`: What a turn's tools do to the session's project, as services over its ``Access``.
- `turn_begin.py`: The worker's claim of a turn: validate the row, resolve access, build the input.
- `turn_input.py`: The turn's input, assembled from its assistant message row alone.
- `turn_log.py`: Per-turn event log with memory and Redis stream implementations.
- `turn_open.py`: The shared turn-opening core, and the interactive chat opener built on it.
- `turn_sink.py`: The in-process half of a turn, with its sink, signals and terminal writes.
- `turn_stream.py`: The viewer's SSE stream of a turn, read from the turn log.
- `versions.py`: The active thread of a session and the versions of its last reply.
- `workdir_actions.py`: What a turn's workdir, network and session-file tools read, as services.
- `workflow_configs.py`: Config files a workflow clone actually ships, so the assistant knows what it can run.

### src/pypsa_app/backend/services/agent/figures

The figure ranker's pure core: which result charts to show unasked, and when.

- `candidates.py`: Layer 0: the deterministic prior over the figures a decision can show. Pure.
- `choices.py`: The query fields a paradigm-2 plot leaves to the decision model.
- `compare_seed.py`: A run's first Compare board: a fixed set of comparisons, no ranker.
- `context.py`: The database reader of the ranker: everything a decision needs, read once into plain values for the pure core (lkslab/pypsa-app#495).
- `digest.py`: Layer 1's state: the digest the figure questions are asked over. Pure.
- `gate.py`: Layer 2: the expected-utility gate over scored figure candidates. Pure.
- `log.py`: The decision log: every ranker decision as a `FigureDecision` row, fired or not, with what the user later did about it (lkslab/pypsa-app#495).
- `provider.py`: The decision call the ranker asks its questions through, as a callable.
- `questions.py`: Layer 1's questions: what the decision model is asked about the figure candidates, and the five levels an answer lands on. Pure.
- `rank.py`: The ranker's orchestration: plan a decision (read, ask, score, gate), then commit what fired to the boards and the log (lkslab/pypsa-app#495).
- `replay.py`: Replay the ranker over a recorded conversation and score its timing.
- `rows.py`: A ledger row as the ranker's candidate input: the one place the ranker's pure core meets the ledger's row type (`read_plan_inputs` and the replay harness both convert through it).
- `trace.py`: The figure decisions of one session, read back for the Figure ranking tab.

### src/pypsa_app/backend/services/charts

Charts as definitions (source, form, query, networks), drawn as ECharts options.

- `aggregate.py`: One statistics query over one network, collapsed onto two grouping columns.
- `board.py`: Boards: the charts drawn for one scope, in order.
- `cache.py`: The chart render cache: an in-process LRU in front of the Redis layer.
- `carriers.py`: Carrier colours and nice names as the records declare them.
- `catalogue.py`: The plot catalogue: the thirteen result plots of #412 as data over the profile.
- `comparisons.py`: The comparison catalogue: fixed plots that set 2 to 12 scenarios side by side.
- `currency.py`: Lettering a chart's money unit with the records' currency.
- `definition.py`: A chart definition: which source draws which form of what query on which networks.
- `directive.py`: The inline `::chart{...}` report directive: write and parse.
- `display_names.py`: Carriers as a Result plot letters them: the rules of `carrier_names.json`, the same table the client's `carrier-names.ts` applies to every chart. Ids in queries and specs stay raw; this is for the words a note or a merge compares.
- `encoding.py`: Which frame column goes where: the one rule behind every generic chart.
- `ledger.py`: The chart ledger: every plot a scope can show, each row drawable or not with the reason.
- `profile.py`: The record profile: what a network is, read once per record for every chart.
- `quantity.py`: Amounts as a note prints them, the way the client's `format.ts` letters a chart: three significant digits, the unit's SI prefix moved with the magnitude (45,299,600 MWh reads 45.3 TWh), `t_co2` lettered "t CO₂". A unit no prefix moves (money, counts) takes a word step (2.5 bn EUR).
- `registry.py`: The source registry: listing and the one render entry point for a definition.
- `render.py`: Rendering a chart definition: records from its networks (or the run's files for an input source), through the cache.
- `sector_annotation.py`: Classify a record's carriers into sectors with the decision model, once.
- `sectors.py`: The sector a bus carrier belongs to, read off its name, and the sector order.
- `source.py`: The protocol every chart source satisfies.
- `spec.py`: The rendered chart's engine constants, error and frame conversion.
- `technology_table.py`: The technology table: technology-data rows sorted into the families the technology cost chart compares, with each row's input carrier, the rules from a network's carriers to rows, and the unit typos read past.
- `titles.py`: A chart's default title, derived from its definition.

### src/pypsa_app/backend/services/charts/compilers

Compilers: tidy frames to theme-neutral ECharts options, no colours.

- `axes.py`: Axes, grid, legend and tooltip shared by the cartesian compilers.
- `bars.py`: Bar charts: one bar per x category, one series per series value.
- `compare.py`: Scenario comparisons: bars per scenario, waterfalls, dot rows, scenario lines, a scorecard and the panels that hold them.
- `dispatch.py`: Dispatch panels: one carrier's operation over a shared, zoomable time axis.
- `duration.py`: Duration curves: each series sorted descending over the share of snapshots, with the mean and threshold shares marked on request.
- `facets.py`: Facets: one frame fanned out into panels on ECharts grids with shared axes.
- `frames.py`: Frame to series plumbing shared by the compilers.
- `geo.py`: The bundled outlines: Europe for a resource map without its context, the world's countries for a price map's regions.
- `graph.py`: The conversion graph: bus carriers as hubs, components drawn between them, each sector laid out on its own and encircled by an ellipse.
- `heatmap.py`: Heatmaps: time on x, one row per series value, colour by value.
- `lines.py`: Line and area charts over a time or category x.
- `network_map.py`: A network on a map: a capacity pie per site, its lines and links between.
- `polygons.py`: Polygons of an input layer on a land outline, at any window.
- `price_map.py`: A network's prices on a map: one region per site, filled by its price.
- `sankey.py`: Sankeys: weighted edges between named nodes, loops drawn as return arcs.
- `treemap.py`: Treemaps: an outer group, its members inside, sized by value.

### src/pypsa_app/backend/services/charts/inputs

Input sources: charts of the files a run reads, not of the networks it writes.

- `catalogue.py`: The input plot catalogue: the figures of what a run starts from that the app can always draw, from its dataset store and no run (lkslab/pypsa-app#496).
- `cells.py`: Weather-cell rasters of a run: the capacity factor and the land open to a technology, one value per 0.3° cutout cell inside a window.
- `emission_history.py`: The greenhouse gas emissions since 1990: the history a target is measured against.
- `energy_balance.py`: The final energy use by sector and carrier: what the countries consume today.
- `files.py`: Which run files each input layer reads, resolved inside the project workdir.
- `forest.py`: The bundled forest mask: forests for a map context whose tiles have none.
- `grid.py`: The grid a run starts from: the lines, DC links and substations of its base network, and the model bus each substation folds into.
- `heat.py`: District heating areas and the rock temperature at depth, from the app's dataset store.
- `industry.py`: Today's industrial sites, from the app's dataset store.
- `industry_heat.py`: Today's industrial heat demand by temperature band, from the app's dataset store.
- `netcdf.py`: One reader at a time for a run's netCDF files.
- `osm.py`: The map context of a window from OpenStreetMap: coast and water, forest, built-up land, rivers, roads, rail, borders and towns.
- `plant_fleet.py`: The existing capacity by fuel: the plant map's companion in numbers.
- `plants.py`: The existing power plants of a run, from its powerplantmatching list.
- `profiles.py`: What each model region offers a renewable technology, as the model sees it.
- `raster.py`: The eligibility grid of a run as an image pinned to a lon/lat window.
- `resource_map.py`: The resource map: one input layer of a run drawn over its map context.
- `shapes.py`: A run's shapes fitted to a map window: its countries, its model regions.
- `technology_assumptions.py`: The technology costs before any network: what technology-data says the technologies of one family cost, read from the app's dataset store.
- `windows.py`: Windows and ground for the input maps that need no run.

### src/pypsa_app/backend/services/charts/sources

Sources: one module per chart source, each exposing a `SOURCE` instance.

- `attribute.py`: The `attribute` source: any component attribute, over its members or over time.
- `capacity_map.py`: The `capacity_map` source: the network on a map, a capacity pie per site.
- `compare.py`: The `compare` source: one statistic across 2 to 12 scenarios, side by side.
- `compare_measure.py`: Measuring one network for a comparison: its statistic as rows of panel, group and sector, in units it states, read with its own profile.
- `compare_scorecard.py`: The comparison scorecard: headline indicators by scenario, each read through the comparison's own `measure`, shaded by its change against the reference.
- `conversion_graph.py`: The `conversion_graph` source: what converts into what, by carrier.
- `conversion_sankey.py`: The `conversion_sankey` source: what converts into what, as a flow diagram.
- `cost_treemap.py`: The `cost_treemap` source: system cost by sector, then carrier.
- `dispatch.py`: The `dispatch` source: one carrier's operation over time, zoomable.
- `emissions.py`: The `emissions` source: carbon emissions of one network by source.
- `price_map.py`: The `price_map` source: a network's electricity price per site on a map.
- `sankey.py`: The `sankey` source: a network's energy balance as flows between carriers.
- `statistics.py`: The `statistics` source: any statistics query, drawn as one of six forms.
- `technology_costs.py`: The `technology_costs` source: what technology-data says a few comparable technologies of one network cost.

### src/pypsa_app/backend/services/datasets

The dataset store: raw pypsa-eur datasets the input plots read, kept by the app.

- `errors.py`: The dataset store's refusals.
- `fetch.py`: Fill the store with one dataset version.
- `queue.py`: Queue fetches into the store as `sync_datasets` tasks, one per version.
- `registry.py`: The datasets the app keeps, by their name in the fork's `data/versions.csv`.
- `store.py`: The store's layout: one folder per dataset version and its manifest.
- `versions.py`: The pinned fork's dataset table and defaults, read once per pin.

### src/pypsa_app/backend/services/map

The map lens: what is lens-specific and nothing shared.

- `catalog.py`: The map lens' source catalog: the attributes a component type can be drawn by.
- `frames.py`: The map lens' time-varying metrics: energy balance per bus, flow per branch.
- `geo.py`: The map lens' payload, one bus carrier's locations, branches, units and conversions.
- `metrics.py`: The map lens' capacity metrics, per bus/carrier and per transmission branch.

### src/pypsa_app/backend/services/networks

Network records: the store, loading, statistics, export and the query door.

- `currency.py`: The currency a project's records are costed in: its workflow profile's.
- `export.py`: Exporting a network record back to a netCDF file on demand.
- `info.py`: A network record's headline facts: axes, component counts, `n.meta` and facets.
- `load.py`: Loading a `pypsa.Network` back out of a record, cached and collected.
- `sql.py`: Read-only ad hoc SQL over a record, for the agent's `query_network` tool.
- `statistics.py`: Functions for generating PyPSA statistics and plots
- `store.py`: A project's networks, as the records its workdir holds.
- `tables.py`: Paged reads of a component's static table, for the network component route.

### src/pypsa_app/backend/services/projects

Project lifecycle: creation, membership, registry, git and workflow.

- `config_deviations.py`: Semantic config diff. Which knobs a config changes vs the workflow default.
- `git.py`: Read-only git access to a project's workflow clone.
- `members.py`: Project-membership service: add, promote/demote, remove and search members.
- `open_file.py`: Opening one network file from the user's own disk as a new project.
- `project.py`: Project listing, creation and the cascade that empties one on delete.
- `registry.py`: Adopting a directory on this machine as a project.
- `workdir.py`: A project's workdir over HTTP: the listing, one file, and an upload.
- `workflow.py`: The workflow clone, the ground truth a project's runs execute from.

### src/pypsa_app/backend/services/reports

Reports: report documents and the cell runs that execute their code.

- `board_send.py`: Send a Results board entry to the Project report (lkslab/pypsa-app#495).
- `cell_runs.py`: Report cell runs: the fence extractor, the run rows, and the sidecar.
- `project_report.py`: The Project report: the one document per project the user curates.
- `report.py`: Reports: owns the row+file invariant, plus response assembly.
- `run_sink.py`: The in-process half of a report cell run, folding driver events into its row.

### src/pypsa_app/backend/services/runs

Run lifecycle: dispatch, control, reconciliation, storage, compute backends.

- `access.py`: Which compute backends a user may run on, and which one a run request picks.
- `backend_registry.py`: Registry mapping backend IDs to `ComputeBackend` instances, and the startup DB sync that feeds it.
- `backends_file.py`: Parses `BACKENDS_FILE` (backends.yaml) into typed backend specs.
- `callback.py`: Notifying an external system that a run changed status.
- `cause.py`: Cause extraction and classification for a failed job.
- `config_snapshot.py`: Capture the config file a run launched with, as a text snapshot.
- `control.py`: Cancel and delete for a run.
- `dispatch.py`: Dispatching a new run: a QUEUED row and its job, local or HPC alike.
- `exec_host.py`: Probe and boot-time verification of the exec host.
- `failures.py`: Summarises a failed run's jobs for the assistant.
- `job_logs.py`: Enrich failed job rows with the tail of the logs their rule wrote, and of the scheduler's own log when those name no cause.
- `logs.py`: Console-tail generators over a run's app-side log (``services/runs/storage.py``).
- `queries.py`: Run listing/filtering, shared by the resource and admin routes.
- `reconcile.py`: The stuck-run sweep, the net for runs no worker will settle.
- `record.py`: Projects the backend's event stream onto ``run_jobs`` rows.
- `status.py`: Run status writes: the guarded ``transition`` and backend status application.
- `storage.py`: App-side per-run console log storage under ``settings.runs_path``.

### src/pypsa_app/backend/services/runs/compute

`ComputeBackend`: the seam between run orchestration and where a job runs.

- `local.py`: `ComputeBackend` over runner's `JobSurface`.
- `slurm_env.py`: The `slurm-ssh` backend's environment setup: pixi bootstrap and a Slurm install job.
- `slurm_ssh.py`: `SlurmSshComputeBackend`: `ComputeBackend` for a `slurm-ssh` row.
- `ssh.py`: `SshSession`: one ControlMaster ssh connection to a slurm-ssh backend's login node, over the system `ssh`/`rsync` binaries via `run_command`.

### src/pypsa_app/backend/services/statistics

Record-backed statistics shared by the chart sources and the map lens.

- `service.py`: A statistics query as a JSON-ready table, for the public route.
- `sources.py`: Component-agnostic machinery for resolving and reading one record "source".
- `support.py`: What the map and charts can show of a record, and the refusal for the rest.
- `time.py`: Shared window/step machinery for the map lens' time-varying queries.

### src/pypsa_app/backend/services/tasks

Short background tasks (clone, upload, convert) as `tasks` rows.

- `queue.py`: Short tasks as rows: queueing, ownership, status mapping, listing, cancel.

### src/pypsa_app/backend/tasks

Background work: the short task bodies and the job bodies of tasks and runs.

- `annotations.py`: Queueing sector classifications: one `annotate` task per record that lacks one.
- `conversions.py`: Queueing network conversions, for the listing and for triggers without a request.
- `figure_seed.py`: Queue the `seed_figures` task: a solved record's first Results board.
- `reaper.py`: The reaper: settle rows whose owner stopped heartbeating, prune finished jobs.
- `run_job.py`: The body of a claimed ``run`` job, local or HPC alike.
- `scope.py`: The scope every job entry point runs inside.
- `short_tasks.py`: The eight short task bodies: clone, upload, upload from URL, convert, annotate, seed_figures, seed_comparisons, sync_datasets.
- `task_job.py`: The body of a claimed ``task`` job, running the task and writing its outcome.
- `tick.py`: The periodic tick: reap and prune, sweep stuck runs, evaluate monitors, resume.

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

### src/pypsa_app/worker

The worker: claims jobs from the ``jobs`` table and runs each in a child process.

- `__main__.py`: The server-mode worker service: ``python -m pypsa_app.worker``.
- `child.py`: The per-job child process: ``python -m pypsa_app.worker.child <kind> <ref_id>``.
- `loop.py`: The worker loop that claims jobs, runs each in a child process or in-loop task and keeps the leases alive.

## src/agent_contract

### src/agent_contract

The knowledge loader, until #299 deletes this package.

- `knowledge.py`: Typed loader for the assistant's knowledge base.

## src/runner

### src/runner

runner - a toolkit for running workflow jobs in processes and microVMs.

- `backend.py`: `ShellBackend`, runner's whole orchestration, over a `Transport`.
- `caching.py`: Snakemake's between-workflow cache layout, shared with the app's local flow.
- `config.py`: runner's one config model.
- `control.py`: The control-directory path contract every run's files live under.
- `events.py`: Parse the JSONL event stream the logger plugin writes.
- `models.py`: Pydantic models for a job's request and status shapes.
- `pixi.py`: The pixi version the app pins, and where its release assets are downloaded from.
- `protocols.py`: The job surface a compute backend drives, SDK-free.
- `settings.py`: The one `VM_*` settings surface: every knob a microVM host needs, shared by the three job classes that ever boot one (the assistant's tool-call VM, its snakemake dry-run, and a real workflow run).
- `snakemake_args.py`: The one owner of snakemake CLI semantics: parse, merge and render the sticky last-flag-wins flag family, refuse the denied flags everywhere and the app-owned reserved flags at the client boundary.
- `transport.py`: The abstract execution boundary every runner command runs through.
- `vmguest.py`: The guest env dicts, per-mount constructors, and quota and git-dir constants that make up the microVM guest environment shared by the run transport and the per-call runtime (`runner.percall.vm`).
- `vmhost.py`: Pure host facts for the microVM runtime, KVM device access, kernel floor, CPU count and memory.
- `vmimage.py`: Guest image resolution shared by the agent's tool runtime and runner's microVM transport, over the microsandbox SDK.
- `vmlifecycle.py`: The VM lifecycle module, the only one under `src/runner/` calling `Sandbox.create`.
- `wrapper.py`: The bash wrapper script that launches one Snakemake run.

### src/runner/exechost

The exec-host process, serving runner's job and call surfaces over HTTP.

- `__main__.py`: Serve the exec-host app with uvicorn.
- `app.py`: The exec-host FastAPI app, `JobSurface` on `/jobs` and `ExecRuntime` on `/calls`.
- `auth.py`: Bearer-secret auth for every exec-host route but `/health`.
- `client.py`: HTTP client for the exec host, implementing `JobSurface` and `Executor`.
- `settings.py`: The exec host's own environment configuration.
- `wire.py`: The exec host's wire models and its one exception-to-status table.

### src/runner/percall

runner's per-call execution shape: ephemeral, one call, one executor.

- `cell_driver.py`: Self-contained IPython cell driver for report cell execution.
- `cell_events.py`: The events a report cell run yields, per-cell start and result then an end.
- `cell_run.py`: Drives `cell_driver.py` through the generic `stream_script` seam.
- `errors.py`: The base error of the executor seam, shared by the policy and the executors.
- `executor.py`: Command execution seam for per-call execution.
- `files.py`: Race-safe file opening for per-call execution and the tools around it.
- `models.py`: Wire models for per-call execution: the exec limits, a project's network records and the project payload a call runs against.
- `pixi.py`: Where the `pixi` binary is, for the processes the app starts itself.
- `policy.py`: The mount policy of a per-call request and the path checks enforcing it.
- `runtime.py`: The tool-call execution runtime seam.
- `script_run.py`: The generic script-running seam: one script, one reserved output path passed as `sys.argv[1]`, shared by every caller that hands the model a script to execute against a project's records.
- `vm.py`: The microVM runtime: `ExecRuntime` and `Executor` over the microsandbox SDK.
- `vmstream.py`: The per-call microVM exec event pump: draining a handle's event stream into buffers, or into a line queue under a deadline and a backlog cap.

### src/runner/plugin/snakemake_logger_plugin_pypsa_app

Standalone Snakemake logger plugin, turns log records into JSONL events.

- `events.py`: The run telemetry's wire schema: one frozen dataclass per event kind.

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
- `boards`: Boards (lkslab/pypsa-app#495, #496): the view a network's Results section and a run's or planned run's Inputs section share, and the strings the chat shares with it.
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
