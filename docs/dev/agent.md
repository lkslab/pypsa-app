# The assistant

Where the assistant runs, where its instructions and knowledge come from, and how a turn flows. What it does for users: [../assistant.md](../assistant.md).

## Where it runs

The assistant runs inside the worker, in both deployment modes: local mode's in-process worker
loop and the server-mode `worker` service claim `turn` jobs and run
each as an asyncio task: `backend/inloop.py` (`drive`) is the one driver for turns, called
from `backend/agent/turn_job.py`. The agent calls services directly with the turn's own `Access`; there is no
HTTP between it and the api.

The worker executes tool calls through `runner.calls`, whose one primitive is `Executor.stream(call)`:
over the exec host's call surface (`POST /calls/stream`) in server mode, with `EXEC_HOST_URL` and
`EXEC_HOST_SECRET`, and in process under `unsafe-process` in local mode, where one `LocalExec` (`services/execution/local.py`) gives
runs and calls the same filtered environment and each turn a fresh call budget
(`CallSurface.for_turn()`). A script travels as the
call's `stdin`: written into the VM-private shadow under `microvm`, piped to the process under
`unsafe-process`, so it never touches the checkout. The worker holds a call surface only when exec
is active; an exec host with `EXEC_RUNTIME=disabled` refuses every call. Runner owns both
execution shapes: per-job transports and per-call `runner.calls`. The worker holds no VM and no KVM
device.

Under `microvm` a tool call sees only a per-project view of the run-files store and the Snakemake
cache. Before each call the exec host builds `<root>/.views/<key>` under each root, holding hardlinks
to every object the project's workdir links to under that root, and mounts it read-only at the root's
own guest path, so the workdir's absolute symlinks resolve and nothing else from either root is
visible. There is no bind fallback. At startup the exec host checks that it sees both roots and can
hardlink into each (`check_view_roots`), lists the result in `/health` as `view_roots`, and refuses to
boot when `VM_STORE_DIR` is unset or a root fails. The dry-run VM still mounts the whole cache.

## Models

`services/llm` owns the instance's model connection: `connection` resolves the saved and env
settings and serves the settings page, `catalogue` curates the `AgentModel` rows every read uses
(no read fetches `/models`), and `probe` holds the httpx calls (list, probe, the test button).
Boot syncs an empty catalogue once from the resolved connection.
`backend/agent/model.py` builds the in-process model from a `ModelConfig`.

A turn runs on one model: the session's choice, resolved against the curated catalogue. It
serves the conversation, titles, compaction and subagents.

Tests meet two seams: `patch_build_model` replaces the one in-process model builder, and
`stub_llm_endpoint` fakes the provider endpoint for the settings-route tests. `forbid_http`
proves a path stays off the network.

## Instruction text

`src/pypsa_app/backend/agent/context/` is the assistant's whole instruction text, markdown instead of Python string
constants:

- `primary.md`, the root.
- `subagents/<name>.md`, subagent configs (frontmatter plus body); `diagnostician` and `bundle_reviewer` are the two.
- `families/<name>.md`, the instruction text of each tool family.
- `skills/<name>/SKILL.md`. `study`, the interview method for a project session, is one: the model
  loads it mid-turn with `load_skill`, which adds its body and its name to the turn's skill set, with no `allowed-tools`; the study family's gate reads that set.
- `fragments/<name>.md`, composable text that code renders with the values only it has (paths,
  workflow urls, monitor state).

`src/pypsa_app/backend/agent/tree.py`'s loader (`load_tree`, the packaged `TREE`) parses and validates the tree at
import, so a malformed file refuses to boot instead of failing at first use; tests point
`load_tree` at fixture trees under `tests/fixtures/context/`. `src/pypsa_app/backend/agent/instructions.py` composes each
turn's instructions from `TREE`, and `primary.py` gates the tools two ways, and a tool shows up only while the turn has not halted
and both gates hold. A family's `available(deps)` reads the turn's deps (a deployment capability,
or the skill set `load_skill` widens mid-turn), wrapped once per family. A per-tool `prepare` covers session state inside a family:
`submit_bundle` shows from pre-bundle, `close_study` at post-oracle. Halt is one `filtered`
wrapper over the combined toolset.

`src/pypsa_app/backend/agent/subagents.py` holds the in-process subagent primitive (`define`, `register`,
`run_subagent`, and the boot-time `verify_registry` check against the context tree).
`run_subagent` is the primitive, and the `delegate(agent, brief)` tool, the one tool of the `subagents` family, is the only
model-facing entry, with no wrapper tools.

`src/pypsa_app/backend/agent/policy_tools.py` exposes the country policy registry (`get_policy_coverage`,
`query_policy`) as two model-facing tools, coverage checked before any table query, so a study's
Policy Context section cites real targets and rules instead of the model's memory.

## Tools

Every tool registers through `effects.tool(toolset, touches=frozenset({...}), part=...)`, stating
the resources a call can change (an empty set included) and the chip part its result adds, if any.
Both go into the tool's metadata and the stream reads them at result time with `effects.of`;
`primary.py` fails at import for a tool name that repeats across families, and the structural test in
`tests/backend/agent/test_agent_effects.py` plus `effects.of` at result time fail an undeclared tool. `ask` is the one tool outside `effects.tool`: a pydantic-ai output tool (`study_tools.ASK_OUTPUT`) that ends the run with no further model request, offered by a `prepare_output_tools` hook in every project chat while the turn is not halted; outside a study its questions carry no position among the required spec keys. `turn_events` emits its `AskPart` as a `part` frame after the run. The turn
stream carries the set on each `tool-result` as `touched`, and the frontend invalidates the
matching caches.

A model-facing tool must cross the auth boundary (a service call with the turn's `Access`), add a UI-rendered
part, or be a reliability-critical structured op; anything else is skill instructions plus
exec. Analysis is the exec path (`run_python` over the project's records); actions the app must own
stay typed. Each current family stands on at least one leg:

| Family | Gate | Criterion leg |
| --- | --- | --- |
| `exec` | exec active | Skill-plus-exec: the assistant composes analysis from the project's records. `read_file`, `write_file` and `edit_file` stay for the host-side verified read and the write refusals while a run is live. `read_file` fetches a cluster-only file up to 1 MiB through the door, and `fetch_files` fetches larger files and directories (`touches` workdir), both via `calls.acall` in `services/agent/files.py`. `dry_run` is the local validation; dispatch is `run_config` in `runs`. |
| `runs` | always | Auth boundary and reliability: dispatch goes through the services, never a script. `monitor` arms a watch over a run or the project's workflow clone the session did not start and ends the turn; the session resumes when it fires. |
| `reports` | always | Reliability-critical structured ops, with an `updated_at` token guarding concurrent edits, and a ref the UI renders. A report image is a workdir file referenced by relative path, which the editor resolves to the workdir route; `file_download_response` serves PNG, JPEG, GIF and WebP inline, but SVG stays an attachment, because inline SVG on the app origin could run script. |
| `charts` | always | UI parts: the result adds chart and chart-ref parts the UI renders (`create_chart` a chart, `place_charts` one chart-ref card per placed entry). The prose lists the presets from `services/charts/presets.py`. A `place_charts` item may be an entry item, `{"entry": <catalogue slug or board row id>}`: it points at a figure already on the board, answers `existing=True` and renders nothing; a hidden catalogue slot is restored by deleting its hide row; an undrawn slug or unknown id refuses the whole batch. `read_chart` reads a chart back by reference (a chat chart by the `chart_id` of its `create_chart` result, a board entry, or the n-th `::chart` line of a report) and returns the definition, frame attrs and directive, plus the stored `line` for a report chart; it touches nothing and adds no part (`services/agent/chart_readback.py`). |
| `networks` | always | Auth boundary and ref strings the UI renders. |
| `knowledge` | the turn carries a knowledge handle (always, general-only when the project is bound to no model) | `list_models` lists the registry (the same `ModelSummary` rows as `GET /api/v1/models`). Without a model the card index and `list_topics` read the general tree, uncovered cards return their concept with a note, and `get_data_quality` and `get_input_figures` error. Reliability-critical structured ops: the per-model projection of a curated corpus the exec sandbox cannot see, since the knowledge tree does not mount into the guest. `get_input_figures` reads the `inputs/*.yaml` cards (`Knowledge.input_files()`): per-file entries with a draw query, which no other card kind holds, fetched on demand so turns that never draw inputs pay no prompt. |
| `policy` | the knowledge tree is present | Same as knowledge, over the country policy registry. |
| `backends` | local mode | Auth boundary: it registers a cluster from an ssh alias through the backend service. |
| `study` | the study skill is loaded; `submit_bundle` from pre-bundle, `close_study` at post-oracle | Reliability-critical structured ops over the study row. |
| `skills` | always | Reliability-critical structured op: it loads a skill by name, adding it to the turn's skills. |
| `subagents` | some registered subagent's requirements hold | Reliability-critical structured op: it runs an in-process subagent (`run_subagent`) and returns its typed output, with the child's tool events tagged on the turn's stream. |
| diagnostician (subagent) | exec active | Reliability: the specialist behind `delegate` that diagnoses a failed run and applies a dry-run-checked config fix. |
| bundle_reviewer (subagent) | exec active and the study skill loaded | Reliability, fresh context before an irreversible step: it reviews the study's bundle read-only and returns a typed `BundleReview`, which `submit_bundle` gates on. Request limit 24. |

### Subagent topology

One primary owns the study's writes and all user-facing text; the diagnostician's config fix is the one child write. A subagent is an investigator (bounded read loop,
typed result) or a reviewer (fresh context before an irreversible step). A child receives a code-assembled
brief plus the primary's prose, returns a typed object that carries its gaps, and never addresses the user.
Depth stays one; the delegation slots, the tree request budget and the salvage pass stay as they are.
Role separation, prompt hiding and citation enforcement are not reasons for a subagent: typed tools and the
study checks do those.

`AGENT_SUBAGENT_MODELS` (server-only) maps a subagent name to a model id. A subagent not listed runs on the
turn's model. Boot checks every name and id against the model catalogue and refuses to start on an unknown one.

## Knowledge base

The knowledge base ships in the wheel as package data under `src/knowledge/base`, a registry root read
in place at `settings.knowledge_path`. The api reads the manifests (model listing, project creation,
settings validation) and the worker reads the cards. `KNOWLEDGE_DIR`
overrides the root, and a checkout's `src/knowledge/base` is the value to point it at; in containers it
must be visible at the same path in `api` and `worker`. The policy tables are not part of it: they come
from the `policy` extra (`policy-registry`, pinned to a git tag in `pyproject.toml`), and a bump
is a hand edit of that tag, since `exclude-newer` does not cover a git pin.

The registry holds `general/` and `models/`:

- `general/{topics,carriers/<book>,methods}` hold model-free cards: the concept;
  `general/quantities.yaml` is the quantity vocabulary.
- `models/<id>/` holds one model: `model.yaml`, then `topics`, `carriers`, `methods`, `inputs`,
  `data_quality/countries`, `gold`, `context`, `configs`, `runs` and `quantities.yaml`.

`configs/<config>.yaml` and `runs/<run name>.yaml` are strict YAML entries read by
`src/knowledge/runs.py` (`Knowledge.configs()`, `.config(id)`, `.runs()`, `.run(name)`). A config
is a model setup: a root carries the config mapping as run and its summary (countries, regions,
resolution, sectors, foresight, horizons, carbon), a variation names `based_on` a root and its
`changes` and inherits every summary field it leaves unset. A run is one execution of a config:
its name is its folder under the checkout's `results/`, with weather year, workflow ref, status
and each solved file's path, horizon, size and SHA-256; a config's status is derived from its
runs. `python -m knowledge.runs --root <checkout> --run <name>` prints a run's `files:` block.
The manifest and `ModelSummary` do not change.

Quantities are what an answer needs, read by `src/knowledge/quantities.py`. The general
vocabulary gives each an id, unit and table columns (after `run`, `weather_year`, `horizon`,
ending in `value`); a model's `quantities.yaml` holds a recipe per id (how, the code of one
`(ds, args) -> list[dict]` function over a solved file opened with xarray, caveats) and the
`driver` program that runs recipes over files and writes `analysis/quantities/<id>.csv`.
`extraction_script` joins the driver and the named recipes; a config's `provides` lists the
quantity ids its runs yield. The `get_quantity` tool returns a quantity with the bound
model's recipe.

`src/knowledge/` is the reader. `Registry.open(root)` lists the model ids and
`.knowledge(id | None)` returns a handle; `Policy.open(root)` is the policy door. Each returns nothing
when its tree is absent, and a registry that fails its checks raises at open. A session binds one
model: the worker's `build_turn_input` opens the handle from the profile's id and puts it on the turn
(`TurnDeps.knowledge`, with `TurnDeps.policy` beside it), and the study gate opens its own the same
way. The project's `model_id` (bound at creation, from `ProjectCreate.model` or `default_model`,
changeable by the first clone request, fixed once cloned) is the one source: a project with none gets the general-only handle, and the
topic tiles (`GET /agent/topics`) read the general tree with no project. The `knowledge` tools show only when the turn carries a handle, the `policy` tools when the tree
is present. The app's workflow profiles load from the manifests, lazily and cached per root.

`model.yaml` is a strict manifest: `schema: 1`, the identity (`id`, `display_name`, `status`), a `card`
block of public metadata and a `workflow` block (repository, `pinned_ref`, retrieved inputs, config
and run rules, specs keys). Boot checks the manifests' spec keys. Unknown keys fail the load.

There are two disjoint card schemas. A general card is model-free frontmatter with an `id`, and an
empty body or one `## Concept`. A model card carries no `id`; it has the kind's section fields and
required `##` headings in order: a topic has Approach, Trade-offs and Limitations, a carrier Approach,
Mechanism and Not covered, a method What and Notes. A section may be empty but its heading is
required. Input figures and per-country data quality stay YAML. A model card without a general twin
is an error at open.

A handle composes the two: a card's `text` is the general file, then the model file, and the tools
keep their `{"card": text}` shape. Listings return every general card with a `covered` flag, true when
the bound model has a card for it. The card index lists only covered cards, and a turn without a
handle sees no cards.

`models/<id>/context/*.md` are instruction fragments. While the model is bound they are appended to
the instructions after the card index, in file-name order.

The frontmatter schemas live in `src/knowledge/schemas/`; `uv run python -m knowledge.schema`
regenerates them, and the markdown lint hook checks the card headings against them.

A card and the code that needs it ship in one PR. Cards cite code and config of the fork by
path and symbol, and a test resolves every citation against a `workflows/pypsa-eur` checkout.

The pin rule: the manifest's `workflow.pinned_ref` is the one pin, and no card carries an anchor.
Preflight and `tests/knowledge/test_card_index_real_tree.py` check the handle's pin against it. A fork
bump is one PR that edits `pinned_ref`. Unit tests never need the shipped cards: they point at
`tests/fixtures/knowledge` through the `knowledge_dir` setting.

Card ids are in-repo ids: a card slug, a carrier id or a method id names a file under
`src/knowledge/base`, and a rename is a change in the same PR as its references.

Gold cases measure the assistant's card retrieval. They sit beside the cards as package data in
`models/<id>/gold/<card kind>.yaml` and `general/gold/<card kind>.yaml` (`registry.yaml` for the
registry kinds), a `cases:` list per file, and `src/knowledge/gold.py` owns the format. A case names no
model, since the directory implies it, and a fact names no anchor. `src/knowledge/gold_set.py`
validates them (`case_errors`): ids are unique, the file stem is the kind of the case's first card,
and every card, section, lever key or input path resolves for the case's model.
`python -m knowledge.gold_set --model <m>` prints the JSON export the testbench reads, with each fact
`anchor` filled from the pin, or the error lines with exit 1. A card PR adds at least one case citing
it, and deleting a card moves its cases in the same PR.

## Turns

The api opens a turn by inserting the assistant row `queued` and a `turn` job in one commit; the
worker claims the job, moves the row to `streaming` and runs it as a task, publishing frames through
`TurnSink`. Frames land in the session log (Redis Streams, or memory in local mode), one log per
session, and any api replica serves it. One open (queued or streaming) turn per session, enforced by
a partial unique index. Cancel is a flag on the turn's job: the api settles an unclaimed job
`cancelled` at once and leaves a held one to its worker, which sees the flag within seconds. The
reaper interrupts a turn when its 30 s `turn` job lease lapsed, or when its open row is older than
`agent_turn_timeout` plus 120 s, which covers a live worker whose turn is stuck in a thread past its
`asyncio.timeout`.

Forks. `POST /agent/sessions/{id}/fork` branches a session at a user message or a completed assistant
message into a new session on a copy of its project (`services/agent/fork.py`, with
`services/projects/fork.py` for the project). The branch keeps each earlier prompt with its active
reply plus the target, and ids embedded in the copied JSON are remapped to the new rows. A fork at an
assistant message leaves the answering user row out, so an ask card stays open. A fork at a user
message queues the reply turn, since nothing else could answer that prompt. Runs are not copied: the
branch reads its ancestors' runs through `Project.forked_from_id` but can only cancel its own.

The session stream is typed. `schemas/session_events.py` defines the seven frames, keyed by `event`:
`message` (a full row upsert on creation, on moving to streaming and at settle), `text-delta`,
`part`, `tool-result`, `session`, `project` and `monitors`, and `WireFrame`, their discriminated
union. Every frame is published to the session's log by `publish`, which assigns the id; there is no
per-turn sequence and no `done` frame, a settled `message` frame ends a turn. A failed reply carries
its `failure` (kind, user-facing message, status) in the row's `failure` column and so in its
`message` frame; the message is built where the exception is caught (`loop.failure_message`), so the
frontend shows it as sent. The agent yields signals only the sink reads (`History`, `DelegationEnd`,
`TitleProposed`, `Compacted`, `NewPart`, defined in `services/agent/turn_sink.py`); `TurnSink` is
the one fold over the message's parts and the only publisher of the turn's frames. Writers outside
the sink (the session routes, claim, refusal) publish through `services/agent/announce.py` after
their commit.

A client reads a session in two steps. `GET /agent/sessions/{id}` returns the view: the session's
fields, its monitors, the active messages and `seq`, the log head read before the rows, so every
frame at or below `seq` is already in them. The open row, if any, is the `messages` entry with
status `queued` or `streaming`, its parts folded so far. `GET /agent/sessions/{id}/stream` opens the
SSE, which starts after the head read before the response headers go out and follows the log for
good, with a keepalive comment on each idle wait. A client that wants nothing missed opens the
stream, then reads the view, and drops the frames up to `seq`. Later frames may repeat what the rows
already hold; applying them is idempotent (`message`, `session` and `monitors` frames are full-row
upserts, live frames are guarded by `parts_seq`). The session lists return summaries (`id`, `name`,
`project_id`, `model`, `updated_at`) without monitors or messages. The log keeps one hour after its
last append and about 10 000 frames.
