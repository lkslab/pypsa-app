# Threat model

What the assistant's execution path defends against, where the line is drawn, and
which routes the agent can reach that no other client can. The enforcement
mechanics of project roles are in [authorization.md](authorization.md); this
document covers the agent side.

## Boundary

The microVM is the security boundary. Model-generated code (exec tool calls,
notebook cells) runs inside it under the `microvm` runtime, with
only the mounts the mount table grants. Anything the model can make a process do
is assumed to be hostile to the host, and the VM is what contains it.

`unsafe-process` is the documented fallback: tool calls run as plain subprocesses
with no boundary. It is for single-user local mode and trusted deployments, and it
is never a defense against model-generated code.

## Trusted tool code

The agent's own Python tools (`src/agent/*_tools.py`) are trusted code, not model
output. They may read project files and network records directly, bypassing the
Executor seam, by design. Only code the model writes crosses into the sandbox.

## Write funnel

Every write an agent tool makes goes through `Executor.write_text`, or `stage` for
a command's inputs (which writes VM-shadowed scratch). That is the single write
policy. Under `microvm` the VM mount table enforces it, so a path the policy
refuses is also a path the VM cannot write. Agent tools never write a project path
with host Python. The backchannel routes and the marked public routes (e.g. close-study) are the
app-side writers (reports, charts, artifacts, figures, bundles, study closing), acting for the
agent with the credential's scope.

## Agent credential

For each turn the app mints a scoped bearer credential and hands it to the agent.
It grants:

- one user: the session's user, with that user's project role;
- one project: the session's project, and no other;
- one job of one kind: a `turn` credential lives `agent_turn_timeout + 60` seconds; a `report_run` credential (one report cell run) lives `report_run_job_timeout + 60` seconds.

Public routes do not honor it by default. Only a route whose `openapi_extra`
carries `SCOPED_CREDENTIAL_ROUTE` (the `x-scoped-credential` marker, value `turn`) accepts a
turn credential, and only `REPORT_RUN_CREDENTIAL_ROUTE` (value `report_run`) accepts a report-run credential, so each kind is honored only by routes marked for it, and a report-run credential grants nothing but its own push; every other public route that resolves a user refuses it with 403. A route that
forgot a scope check therefore fails closed. A marked route must resolve the
project through `require_project`/`resolve_access` (or pass `credential_scope`
explicitly) so the credential's project is checked against the
one the request addresses; a marked cross-project list built on
`visible_projects_clause` would leak.

An invalid or expired bearer never falls back to a session cookie. The request is
refused instead, so a stale credential cannot silently act as the browser user. An invalid bearer
is rejected with 401 before rate-limit accounting; the verification is one HMAC
compare and brute-forcing the signature is infeasible, so the unthrottled
rejection path is accepted.

Private backchannel routes (below) additionally bind to the turn's session: they
resolve the session, its project and the credential's turn from the credential and act
only on those.

## Turn push

The agent reports a turn by pushing numbered event batches to
`POST /api/v1/agent/turns/{message_id}/push`. The route is public and marked
`SCOPED_CREDENTIAL_ROUTE`, not a backchannel module, so the inventory table is
unchanged. It accepts only the credential minted for the turn in its path
(`require_turn_credential`): a credential for another turn, a cookie and an
auth-disabled caller all get 403. It writes only that turn's message row and that
turn's log; the agent holds no Redis or database credential. A push to a settled row
is dropped and answered with `cancel`, so a stale agent stops.

## Report run push

A report cell run is a detached agent job that pushes numbered cell events to
`POST /api/v1/reports/{report_id}/runs/{run_id}/push`. The route is public and marked
`REPORT_RUN_CREDENTIAL_ROUTE`, not a backchannel module, so the inventory table is
unchanged. It accepts only the credential of the run in its path
(`require_report_run_credential`): a credential for another run, a turn credential, a
cookie and an auth-disabled caller all get 403. It writes only that run's row and its
report's sidecar; the agent holds no database credential. A push to a settled row is
dropped and acked with `cancel`, so a stopped or superseded job stops on its next ack,
and a deleted row answers 410.

## Convergence rule

A new agent need goes on the public API as a route marked `SCOPED_CREDENTIAL_ROUTE`.
A private backchannel route exists only when the public API cannot serve the need,
and its row in the inventory below states why. `tests/test_backchannel_inventory.py`
diffs the table against the routes mounted from
`pypsa_app.backend.api.routes.agent.backchannel` and fails on any difference. It
also fails if a backchannel route carries the marker, since a marked route belongs
on the public API.

## Backchannel inventory

Paths are the full mounted paths, `/api/v1/agent` included, and are what the
inventory test parses. A dash in the counterpart column means the public API has
nothing equivalent.

| Method | Path | Public counterpart | Why private |
|--------|------|--------------------|-------------|
| `POST` | `/api/v1/agent/workflow` | `POST /api/v1/projects/{project_id}/workflow` | Session-bound: arms a task monitor on the session (the clone is the same `clone_workflow_flow`) |
| `POST` | `/api/v1/agent/runs` | `POST /api/v1/runs/` | Session-bound: the run is owned by the session |
| `POST` | `/api/v1/agent/runs/{run_id}/cancel` | `POST /api/v1/runs/{run_id}/cancel` | Session-bound: checks the session may cancel the run |
| `POST` | `/api/v1/agent/monitors` | - | Session-bound: arms a monitor on the session |
| `GET` | `/api/v1/agent/reports` | `GET /api/v1/reports/` | Session-bound: the session's own report |
| `POST` | `/api/v1/agent/reports` | `POST /api/v1/reports/` | Session-bound: the session owns its report |
| `POST` | `/api/v1/agent/reports/edit` | `PUT /api/v1/reports/{report_id}` | Session-bound: edits the session's report in place |
| `POST` | `/api/v1/agent/figures` | - | Session-bound: figures live in the session directory |
| `GET` | `/api/v1/agent/workdir/live-run` | - | Session-bound: reports whether the session can cancel the blocking run |
| `POST` | `/api/v1/agent/bundle/submit` | - | Session-bound: gates the session's bundle and dispatches it as the session's run |
| `POST` | `/api/v1/agent/bundle/stage` | - | Session-bound: materializes the session's next submission in its own dir for the agent's dry run; `submit` dispatches it by index |
| `GET` | `/api/v1/agent/networks` | - | Agent-only data: the landing summary of the project's ready records (solved flag, axes, facets) |
| `POST` | `/api/v1/agent/networks/query` | - | Agent-only data: SQL over a network record |
| `GET` | `/api/v1/agent/workflow-configs` | - | Agent-only data: the workflow's config files |
| `GET` | `/api/v1/agent/artifacts/check` | `GET /api/v1/agent/sessions/{session_id}/artifacts/check` | Convergence blocked: the public twin is unmarked and cookie-only, so the credential cannot reach it; merging it is a follow-up |
| `GET` | `/api/v1/agent/artifacts/{name}` | `GET /api/v1/agent/sessions/{session_id}/artifacts/{name}` | Shape drift: creates `specs.yaml` on first read, where the public twin only peeks |
| `GET` | `/api/v1/agent/runs/{run_id}` | `GET /api/v1/runs/{run_id}` | Shape drift: the run is project-scoped like the public one; private adds the session-relative `dispatched_by_session` flag and the `log_lines` tail |
| `PUT` | `/api/v1/agent/artifacts/{name}` | - | Agent-only data: writes a session artifact |
| `POST` | `/api/v1/agent/artifacts/{name}/edit` | - | Agent-only data: edits a session artifact in place |
| `POST` | `/api/v1/agent/project-figures` | - | Agent-only data: creates a project figure bundle |
| `GET` | `/api/v1/agent/project-figures/{figure_id}` | `GET /api/v1/projects/{project_id}/figures/{figure_id}/meta.json` | Shape drift: returns `generate.py` and meta, and `generate.py` is served by no public route |
| `PUT` | `/api/v1/agent/project-figures/{figure_id}` | - | Agent-only data: replaces a project figure bundle |
| `POST` | `/api/v1/agent/backends` | - | Agent-only data: registers a compute backend from chat (local mode only; 403 in server mode) |
| `POST` | `/api/v1/agent/statistics` | `POST /api/v1/statistics` | Shape drift: row cap plus `total_rows` in the response |
| `GET` | `/api/v1/agent/bundle/preview` | - | Session-bound: previews the session's own bundle fold before submission |
| `GET` | `/api/v1/agent/files` | - | Agent-only data: lists the session directory's files, a bundle `data` change's sources |
| `GET` | `/api/v1/agent/files/{path:path}` | - | Agent-only data: reads a session file |
| `PUT` | `/api/v1/agent/files/{path:path}` | - | Agent-only data: writes a session file |
| `GET` | `/api/v1/agent/figures/assumptions/catalogue` | - | Agent-only data: the workflow's cost rows the assumptions planner chooses from |
| `POST` | `/api/v1/agent/figures/assumptions` | - | Session-bound: draws the assumptions chart into the session's figures |
| `GET` | `/api/v1/agent/project-figures` | - | Agent-only data: lists project figure bundles with their scripts |
| `POST` | `/api/v1/agent/project-figures/draw` | - | Agent-only data: stores an app-drawn chart as a scriptless project figure bundle |
| `POST` | `/api/v1/agent/networks/statistics` | - | Agent-only data: batch `n.statistics` off the record with an app-side resample and row cap |
| `POST` | `/api/v1/agent/networks/figures/compare` | - | Agent-only data: draws a comparison figure over several project networks |
| `POST` | `/api/v1/agent/networks/{network_path:path}/figures` | - | Agent-only data: draws a network's standard figures off its record |
| `GET` | `/api/v1/agent/charts/recipes` | `GET /api/v1/charts/recipes` | Shape drift: same recipe list, served under the agent prefix so the credential reaches it |
| `POST` | `/api/v1/agent/charts` | `POST /api/v1/projects/{project_id}/charts` | Shape drift: project is the turn's, and the response is the directive and lint rather than the row |
