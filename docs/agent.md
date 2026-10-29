# The assistant

Where the assistant runs, where its instructions and knowledge come from, and how a turn flows.

## Where it runs

The assistant runs inside the worker, in both deployment modes: local mode's in-process worker
loop and the server-mode `worker` service claim `turn` jobs and run
each as an asyncio task: `backend/inloop.py` (`drive`) is the one driver for turns and report cell
runs, called from `backend/agent/turn_job.py` and `services/reports/cell_job.py`. The agent calls services directly with the turn's own `Access`; there is no
HTTP between it and the api.

The worker executes tool calls through `runner.calls`, whose one primitive is `Executor.stream(call)`:
over the exec host's call surface (`POST /calls/stream`) in server mode, with `EXEC_HOST_URL` and
`EXEC_HOST_SECRET`, and in process under `unsafe-process` in local mode. A script travels as the
call's `stdin`: written into the VM-private shadow under `microvm`, piped to the process under
`unsafe-process`, so it never touches the checkout. The worker holds a call surface only when exec
is active; an exec host with `EXEC_RUNTIME=disabled` refuses every call. Runner owns both
execution shapes: per-job transports and per-call `runner.calls`. The worker holds no VM and no KVM
device.

## Models

`services/llm` owns the instance's model connections: `connection` resolves the saved and env
settings and serves the settings page, `catalogue` curates the `AgentModel` rows every read uses
(no read fetches `/models`), and `probe` holds the httpx calls (list, probe, the test buttons).
Boot syncs an empty catalogue once from the resolved connection, so an env-configured instance is
ready without an admin opening the models page.
`backend/agent/model.py` builds the in-process model from a `ModelConfig`.

A turn carries two roles. `chat` serves the conversation, titles and compaction. `decision`
answers the retitle's yes/no drift check and is optional: without a saved decision model it falls
back to `chat`. The decision URL (`AGENT_DECISION_URL`, or the settings page) picks its transport.
Unset, the decision model answers as a structured yes/no over the chat base URL. Set, one
Decisions API request answers, and a failure is an error with no fallback to the structured path.
Changing the decision URL drops the saved decision model.

Tests meet two seams: `patch_build_model` replaces the one in-process model builder, and
`stub_llm_endpoint` / `stub_decision_post` fake the provider endpoints for the settings-route
tests and `decide`. `forbid_http` proves a path stays off the network.

## Instruction text

`src/pypsa_app/backend/agent/context/` is the assistant's whole instruction text, markdown instead of Python string
constants:

- `SYSTEM.md`, the root.
- `agents/<name>.md`, agent configs (frontmatter plus body); `assistant` is the one primary.
- `skills/<name>/SKILL.md`. `study`, the interview method for a project session, is one: the model
  loads it mid-turn with `load_skill`, and its `allowed-tools` name the toolsets that load widens.
- `fragments/<name>.md`, composable text that code renders with the values only it has (paths,
  workflow urls, monitor state).

`src/pypsa_app/backend/agent/context.py`'s loader (`load_tree`, the packaged `TREE`) parses and validates the tree at
import, so a malformed file refuses to boot instead of failing at first use; tests point
`load_tree` at fixture trees under `tests/fixtures/context/`. `src/pypsa_app/backend/agent/tools.py` composes each
turn's instructions from `TREE` and gates every toolset on one filter: a tool shows up only while
the turn has not halted and its toolset is named by the primary or a loaded skill
(`skill_tools.toolsets_in_effect`).

`src/pypsa_app/backend/agent/subagents.py` holds the in-process subagent primitive (`define`, `register`,
`run_subagent`, and the boot-time `verify_registry` check against the context tree).
`run_subagent` is the primitive, and the core `delegate(agent, brief)` tool is the only
model-facing entry, with no wrapper tools.

`src/pypsa_app/backend/agent/policy_tools.py` exposes the country policy registry (`get_policy_coverage`,
`query_policy`) as two model-facing tools, coverage checked before any table query, so a study's
Policy Context section cites real targets and rules instead of the model's memory.

## Tools

Every tool registers through `effects.tool(toolset, touches=frozenset({...}), ...)`, stating the
resources a call can change, an empty set included; `tools.py` fails at import for an undeclared
tool. The turn stream carries the set on each `tool-result` as `touched`, and the frontend
invalidates the matching caches.

A model-facing tool must cross the auth boundary (a service call with the turn's `Access`), add a UI-rendered
part, or be a reliability-critical structured op; anything else is skill instructions plus
exec. Analysis is the exec path (`run_python` over the project's records); actions the app must own
stay typed. Each current family stands on at least one leg:

- Runs and workflow (`snakemake`, `run_config`, `cancel_run`, `clone_workflow`, `get_run_status`):
  auth boundary and reliability, since dispatch goes through the services and never a script.
- `delegate`: reliability-critical structured op. It runs an in-process subagent (`run_subagent`)
  and returns its typed output, with the child's tool events tagged on the turn's stream.
- `monitor`: reliability-critical structured op. It arms a watch over a run or task the session did
  not start and ends the turn; the session resumes when the watch fires.
- `add_backend`: auth boundary, since it registers a cluster from an ssh alias through the
  backend service. Local mode only.
- `load_skill`: reliability-critical structured op. It loads a skill by name and widens the toolsets
  its `allowed-tools` name.
- Exec primitives (`run_python`, `run_shell`, `read_file`, `write_file`, `edit_file`): the
  skill-plus-exec side, where the assistant composes analysis from the project's records.
  `read_file`, `write_file` and `edit_file` stay as exec primitives for structured behaviour exec
  alone would not give: the host-side verified read, and the write refusals while a run is live.
- Report (`read_report`, `edit_report`, `save_report`): reliability-critical structured ops, with an
  `updated_at` token guarding concurrent edits, and a ref the UI renders.
- Charts (`list_chart_sources`, `create_chart`): the result adds a chart part the UI renders.
- `list_networks`: auth boundary and ref strings, since it returns the ref strings the UI renders.
- Knowledge (`list_topics`, `get_topic_card`, `get_data_quality`, ...) and policy
  (`get_policy_coverage`, `query_policy`): reliability-critical structured ops. Each is the
  per-model projection of a curated corpus the exec sandbox cannot see, since the knowledge tree does
  not mount into the guest.
- Study tools (`settle_spec`, `drop_spec`, `write_bundle`, `check_study`, `submit_bundle`,
  `close_study`): reliability-critical structured ops over the study row.

## Knowledge base

The knowledge base is the `src/pypsa_app/knowledge` submodule (private `lkslab/zygon-knowledge`),
shipped as `pypsa_app` package data and read in place at `settings.knowledge_path`. Bump the
gitlink to ship new knowledge content. `KNOWLEDGE_DIR` overrides the root, for local mode or a
checkout visible at the same path in the `api` and `worker` containers.

`src/agent_contract/knowledge.py` resolves cards under that root, and the retrieval toolset
(`src/pypsa_app/backend/agent/knowledge_tools.py`) is hidden when the turn carries no knowledge config. The Docker
image and the wheel refuse to build without the tree (`make knowledge` initialises it; CI uses the
`KNOWLEDGE_REPO_TOKEN` Actions secret), so unit tests never need it and point at
`tests/fixtures/knowledge` instead.

## Turns

The api opens a turn by inserting the assistant row `queued` and a `turn` job in one commit; the
worker claims the job, moves the row to `streaming` and runs it as a task, writing numbered events
through `TurnSink`. Events land in the turn log (Redis Streams, or memory in local mode), and any api
replica serves the SSE from it, resuming on `Last-Event-ID`. One open (queued or streaming) turn per
session, enforced by a partial unique index. Cancel is a flag on the turn's job: the api settles an
unclaimed job `cancelled` at once and leaves a held one to its worker, which sees the flag within
seconds. The reaper interrupts a turn when its 30 s `turn` job lease lapsed, or when its open row is older
than `agent_turn_timeout` plus 120 s, which covers a live worker whose turn is stuck in a thread
past its `asyncio.timeout`.

The turn stream is typed. `schemas/turn_events.py` defines the eight wire events (`snapshot`,
`text-delta`, `part`, `tool-result`, `usage`, `title`, `failure`, `done`) and `WireEvent`, their
discriminated union. The agent yields wire events plus signals only the sink reads (`History`,
`DelegationEnd`, `TitleProposed`, `Compacted`, `NewPart`, defined in `services/agent/turn_sink.py`);
`TurnSink` is the one fold over the message's parts and the only writer of `title` and `done`. A
failure's `message` is user-facing, built where the exception is caught (`loop.failure_message`),
so the frontend shows it as sent.

Report cell runs take the same shape: the api inserts a `report_runs` row (one running per
report, partial unique index) and a `cell_run` job, the worker runs the cells and lands each event
on the row and the outputs sidecar, and the reaper settles a cell run `error` when its job lease lapsed, or `timeout` when its row is
older than `report_run_job_timeout` plus 120 s.
