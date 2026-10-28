# The assistant

Where the assistant runs, where its instructions and knowledge come from, and how a turn flows.

## Where it runs

The assistant runs inside the worker, in both deployment modes: local mode's in-process worker
loop and the server-mode `worker` service claim `turn` jobs (`backend/agent/runners.py`) and run
each as an asyncio task. The agent calls services directly with the turn's own `Access`; there is no
HTTP between it and the api.

The worker executes tool calls through `runner.percall`: over the exec host's call surface
(`POST /calls/{run,stream,write-text}`) in server mode, with `EXEC_HOST_URL` and
`EXEC_HOST_SECRET`, and in process under `unsafe-process` in local mode. Runner owns both
execution shapes: per-job transports and per-call `runner.percall`. The worker holds no VM and no KVM
device.

## Instruction text

`src/pypsa_app/backend/agent/context/` is the assistant's whole instruction text, markdown instead of Python string
constants: a root `SYSTEM.md` (Bob's identity, what the app is, the citation rule and the knowledge rules), one
`agents/<name>.md` per agent (YAML frontmatter plus the body), the skills under
`skills/<name>/SKILL.md` (`study` and `playground`, each a body and the `allowed-tools` toolsets
it brings), and the `fragments/<name>.md` that code renders with the values only it has
(`$placeholder`s: paths, workflow status, the tile, the landing state, the study's stage blocks,
monitor state). An agent's `mode` is `primary` (`bob`, the `default` and the only one; its
`tools:` names the toolsets it always sees), `nested` (the assistant's own nested agents, below:
the body is the instructions, `request_limit` the cap, while the typed input and output, the tools
and the dispatch tool stay in their module, which reads `TREE.nested(name)`) or `subagent` (main's
`delegate` primitive, the diagnostician). `src/pypsa_app/backend/agent/context.py`'s loader (`load_tree`, the
packaged `TREE`) parses and validates the tree at import, so a malformed file refuses to boot
instead of failing at first use; tests point `load_tree` at fixture trees under
`tests/fixtures/context/` instead, and read the words a test pins off the tree through
`tests/helpers/prompts.py`. The rule: every instruction text lives in the tree; tool docstrings,
tool results and errors, and dispatch-prompt field labels stay in code.

Two subagent mechanisms coexist on dev. `src/pypsa_app/backend/agent/subagents.py` is main's in-process primitive
(`define`, `register`, `run_subagent`, and the boot-time `verify_registry` check against the
context tree), whose one user is the diagnostician behind `agent/runs_tools.py`'s `diagnose_run`.
The assistant's other nested agents (`scoper.py`, `runner.py`, ...) run through
`src/pypsa_app/backend/agent/subagent.py`'s `run_nested`, a bridge onto the same delegation events, slots and tree
budget, and register in `src/pypsa_app/backend/agent/nested_agents.py` for the Context tab. Each converges onto the
one delegation path with its own slice.

## Bob

The assistant is one agent, Bob, and there are no modes to switch: his context adapts per request
to the turn's state and to the skills in effect. `src/pypsa_app/backend/agent/tools.py` holds the one module-level
`Agent`, whose `TOOLSETS` map every name `agents/bob.md`'s `tools:` or a skill's `allowed-tools`
may use to a toolset (`analyse` is a filtered view that yields to its full toolset once both are
in effect: the run tools' results analyst alone, Bob's own; `study` holds the study skill's
`promote_network`), and `_visible` is the one gate each is wrapped in: a tool
shows only while the turn has not halted and Bob's config or a skill in effect names its toolset,
with each tool's own `prepare` hook (project, exec, knowledge, stage) on top. The model loads a
skill with `load_skill` (`src/pypsa_app/backend/agent/skill_tools.py`, behind a halt-only gate), which adds it to
`TurnDeps.skills`, so its body joins the instructions and its tools show from the next step on.
The session's `AgentSession.skills` column is the whole skill set, nothing derives skills from
state: `build_turn_input` snapshots it into `TurnInput.skills`. Every
change is a write: `services/agent/skills.py`'s `record_loads` unions in a turn's loads when it
completes. Nothing else loads a skill: the landing tile a chat was opened from is recorded on the
session (`study_type`) and reaches no prompt, and the composer sends no skill with a message, so a
chat opened from the "Clean procurement" tile and one that typed the sentence the tile seeds run
the same interview, the model offering the study and loading it on the user's yes, and loading
the playground on its own for a concept question. The study is in effect once loaded, and it closes
when its submission's networks are imported (`services/agent/handover.py` promotes them,
`Network.source_run_id`, and `close_study` drops the recorded load; only a later load reopens it).
The instructions are `src/pypsa_app/backend/agent/prompt.py`'s `compose`, re-read on every model request, which the
Context tab (`knowledge_docs.instructions_text`) renders through the same `instruction_blocks`:
Bob's root and body and the skill catalog, the project sentence (at the workflow's status), the
user's backends when there is a choice and his landing block, the body of every skill in effect,
then, with the study in effect, its manner, core and stage block (the chat block without a
project), with the playground the toy index, then the session's own instructions and the monitor
notice. A skill loaded mid-turn therefore widens that same turn:
saying yes to a study, or asking how the merit order works, is answered by the next step of the
same reply.

Bob works from the landing state: a network in the project, a `specs.yaml` as context (filled by
the study, or the empty scaffold `ensure_specs` writes at session creation) and the project's
workdir. The turn carries that state as `ProjectDirInfo.networks` and `.specs`
(`services/agent/landing.py`'s `landing_state`, read in `turn_input.build_turn_input` so the resume turn
after a handover already lists the promoted networks; the same summary backs the agent's
`list_networks` (`services/agent/workdir_actions.py`), `solved` read per call off the record's output frames since pypsa's
`objective` never survives the record round trip), and `prompt.landing_text` renders it with a
State line (a study's results / the user's own network / no network yet). His own toolsets are the
scoper's dispatches, `analyse`, `show_plots` (`src/pypsa_app/backend/agent/network_tools.py`: puts catalogue
plots on a network's Results board by ledger row id, and a study's input plots on its planned run's or run's
Inputs board by an `inputs/<planned|run>/<id>#<slug>` row id, see the Project report below), the report tools (the `core`
toolset in `src/pypsa_app/backend/agent/tools.py`) and `src/pypsa_app/backend/agent/project_tools.py`'s floor
(`list_networks`, the clone tools, `read_file`). On the handover resume he dispatches
`analyse_results` on the run unasked (it needs the exec config, which a completed study implies);
in a session the user brought a network to he offers a plot from the network's plots line (the
landing block lists each network's drawable catalogue plots and the board's) unless the first
message asks for one. The study skill brings the run tools, the artifact, check, bundle and
runner toolsets, upstream's dispatch toolset and its own `study` toolset; its
text is `skills/study/SKILL.md` (a short orientation) and the `study-manner`, `study-core`, `chat`
and `stage-*` fragments: the core is the specs contract of a project session, `chat` the block of
a session without a project (no Project report there), and one block per referee stage (post-oracle is
the failure path only: a passed submission closes the study before the next turn), so a turn reads
only the block for its stage. The backend computes the stage (`services/agent/stage.py`:
post-oracle once a bundle run completed, pre-bundle once the specs' pre-bundle keys are settled,
scoping otherwise) and passes it as `ProjectDirInfo.stage`; the toolsets' `prepare` hooks gate on
it (`submit_bundle` from pre-bundle; `promote_network` and the post-oracle dispatches from
post-oracle), and the artifact writes are checked at it.

The playground skill is for a user who wants a concept explained or a small what-if tried rather
than the project's networks read or a study built; its body is `skills/playground/SKILL.md` (the
teaching method), its toolset `toy`, and the prompt carries the toy index while it is in effect.
Its tools are `src/pypsa_app/backend/agent/toymodel_tools.py` over the knowledge submodule's `toymodels/` shelf
(`src/agent_contract/knowledge.py`'s `toymodel_*` loaders, path-guarded like the cards):
`list_toy_models`, `open_toy_model` (card plus `results.yaml` values) and `read_toy_code`; a toy
number that carries a point is filed with `edit_report`. The toys' committed charts are not shown
in the chat until a chart source reads toy results. The Context tab serves `toymodels`,
`toymodels/<slug>` and `toymodels/<slug>/model.py`.

## Nested agents

Neither agent reads a card, queries a table, debugs a run or renders a chart itself: it dispatches
a nested agent as a tool and relays the typed brief. `src/pypsa_app/backend/agent/subagent.py` (`run_nested`) runs
every nested agent on the turn's model, tree budget and delegation slots, capped in requests, with
its tool calls pushed onto the turn's event queue tagged `agent`/`parent_id` between
`delegation-start` and `delegation-end` (so each run leaves an `agent_runs` row), which the
Context tab lists under the dispatching call; `src/pypsa_app/backend/agent/nested_agents.py` registers each one so
the tab can also show its instructions (its `agents/<name>.md`, `mode: nested`) and tools
(`subagents/<name>/...`). The agents:

- `scoper.py` (`scope_question`): data quality, one topic card with its approach, trade-offs and
  limitations, the carrier cards the question or its `carriers` argument names, the topic's
  methods, over `knowledge_tools.py`'s impls. Every topic can be modelled, the approach is what
  the consultant affirms the study with, the trade-offs (where the study spends resolution,
  compute and scenarios) it raises at the scoping question each bears on, the limitations what it
  states once specs.yaml is complete, a data-quality flag is only an absent family the answer
  rests on, and a brief with `carriers_needed` tells it to settle the specs' `carriers` key:
  which technology, dispatching again with it, or none in particular, null.
- `policy_researcher.py` (`research_policy`): coverage then rows, over `policy_tools.py`'s impls,
  each item carrying the name, source URL, table and record id a Policy Context bullet needs;
  dispatched at scoping before the policy card, the last scoping key, whose options are its items;
  again in pre-bundle only for a policy the user raises that they do not cover.
- `diagnostician.py` (main's `delegate` subagent behind `runs_tools.py`'s `diagnose_run`):
  `failed_jobs`, inspection, a dry-run-validated config fix, over `exec_tools.py`'s impls; never
  dispatches.
- `results_analyst.py` (`analyse_results`): resolves each scenario's network to its record
  (`get_scenarios`, the run status plus `list_networks`; a pathway's other horizons are the
  run's solved records beside it), reads the headline numbers with `network_statistics`
  (`workdir_actions.network_statistics`, `n.statistics` by name with an app-side `resample`, capped)
  and `query_network`, and returns them with the settlement's findings and a plain summary. It
  draws no chart: a landed network's figures are its Results board, seeded by
  `tasks/figure_seed.py`, and a run's comparisons its compare board.
- `runner.py` (`compile_bundle`): the only writer of `bundle.yaml`, iteration 1 at pre-bundle and
  every later iteration, a diagnostician fix or a user's refinement or sensitivity; it reads
  `specs.yaml`, the topic, carrier and method cards the specs names, writes through the artifact
  services, works down the referee's verdict and previews the fold through
  `bundle_actions.preview_session_bundle`, so the bundle contract lives in its instructions and nowhere the
  consultant reads.

The consultant's own artifact writes are `specs.yaml` only (its free-form `notes` key carries
confirmed facts the runs must respect that no typed key holds), its self-check is `check_specs`,
and `submit_bundle` gates on the specs and bundle checks, never on the Project report.

## The Project report and submissions

The Project report is the one document per project the user curates (a `Report` row flagged
`project_report`, one per project by a partial unique index, made on first use by
`services/reports/project_report.py`; `GET /projects/{id}/report` hands it out and
`ProjectResponse.report_id` names it once it exists). Charts reach it two ways: the user's
"Send to project report" on a Results board entry (`services/reports/board_send.py` appends the
entry's `### title`, gist and `::chart{...}` block once), and the agent's `core` toolset
(`read_report`, `edit_report`, `save_report`, always visible, listed in `bob.md`'s `tools:`) over
`services/agent/turn_actions.py`. The rule `bob.md`, `SYSTEM.md` and the fragments carry: the agent
offers a chart for the report in one line and files it only on an explicit yes, never unasked; a
nicer version of a chart already there is offered as a swap. The document's shape
(`### <headline>`, a gist, one chart directive) is taught in `edit_report`'s description and nowhere else;
`edit_report` replaces one quoted snippet without an `updated_at` token, a save over an empty
report needs no token, and `save_report` over content checks the latest token (a stale one returns
a 409 with the current copy). `agent/events.py` turns an `edit_report` or `save_report` tool event
into a `report-ref` part (deduped by report id) the frontend uses to refresh an open report tab,
and a `show_plots` result into one `chart-ref` part per board entry, the compact card the chat
draws instead of the chart. There is no referee for the report and no report artifact:
`ARTIFACT_NAMES` is `specs.yaml` and `bundle.yaml`. Reports written before the Project report
existed stay plain reports (greenfield, lkslab/pypsa-app#495).

A study session also has input plots (lkslab/pypsa-app#496): maps of what a run starts from (built-up
land, the wind, solar and offshore resource per weather cell, existing plants, the grid today), drawn
from the app's dataset store (`services/datasets/`) rather than a run's files, framed on the settled
`countries`. A session is a study here while the `study` skill is in effect (or once its study
closed), whichever way the skill was loaded. The landing lists them under the session's scope
(`services/agent/planned_run.py study_inputs`): the planned run until a bundle run is dispatched, then that run, whose dispatch moves
the planned board over (`bundle.dispatch_staged`, `planned_run.carry_over`). The figure ranker weighs
them in plain turns and fires an event over them when the specs settle or move `countries`.

A submission executes as one run in upstream pypsa-eur's `run.scenarios` form
(`services/agent/bundle.py`): one folded base config, one scenarios file of per-scenario partial
configs, `run.name` the specs' scenario list, and `run.shared_resources.policy` decided by the
harness (`model_profile.sharing_decision`: `base` unless a scenario changes a key a horizon-free
rule reads, then `false`); the referee refuses `run.*` and `custom_rules` in bundles and method
cards and refuses per-scenario `foresight`, `planning_horizons` and `data.*`, which pypsa-eur
fixes for the whole submission. A submission never writes the workflow checkout: method payloads,
bundle code/rule changes and data files are staged into its own submission directory
(`services/agent/staging.py`, written through `workdir.py`), reach the run via the fork's
`custom_rules` include key and the folded config, and `run.prefix` namespaces its outputs per
submission. The agent's run status read (`run_view.build_run_view`) carries a failed run's log tail and a bundle run's submission,
every scenario with the network it produced and the scenarios the workflow reported failed, so the
analyst and diagnostician self-serve.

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
- Artifact, bundle and check tools: reliability-critical structured ops over `.pypsa-app/` state.

## Knowledge base

The knowledge base is the `src/pypsa_app/knowledge` submodule (private `lkslab/zygon-knowledge`),
shipped as `pypsa_app` package data and read in place at `settings.knowledge_path`. Bump the
gitlink to ship new knowledge content. Cards are re-read on every call, so edits under that path
are live. To work on a sibling `../zygon-knowledge` checkout instead, local mode sets
`KNOWLEDGE_DIR=<path>` (gitignored `.env`, read on the next `uv run pypsa-app`; in the Docker
stack the checkout must be visible at the same path in the `api` and `worker` containers), and the
Docker dev stack bind-mounts it over the submodule path through a gitignored
`compose/compose.local.yaml` that `make dev` layers on when present. The gitlink is still what
ships.

`src/agent_contract/knowledge.py` resolves cards under that root and the two research dispatches
(`src/pypsa_app/backend/agent/scope_tools.py`) are hidden when the turn carries no knowledge config. The Docker
image and the wheel refuse to build without the tree (`make knowledge` initialises it; CI uses the
`KNOWLEDGE_REPO_TOKEN` Actions secret), so unit tests never need it and point at
`tests/fixtures/knowledge` instead. The tree's layout is `topics/` (one card per topic, a
`models[]` section per model), `carriers/<book>/` (one card per technology or demand, two books,
not wired to topics: the scoper lists them on demand), `methods/`,
`data_quality/<model>/countries/`, `policy/` and `basemaps/`; `archive/` is never read
(`baselines/` is legacy, no longer read). There is no version marker: a topic is listed for a
model when it has a section for it, and everything outside `archive/` is usable.

## Turns

The api opens a turn by inserting the assistant row `queued` and a `turn` job in one commit; the
worker claims the job, moves the row to `streaming` and runs it as a task, writing numbered events
through `TurnSink`. Events land in the turn log (Redis Streams, or memory in local mode), and any api
replica serves the SSE from it, resuming on `Last-Event-ID`. One open (queued or streaming) turn per
session, enforced by a partial unique index. Cancel is a flag on the turn's job: the api settles an
unclaimed job `cancelled` at once and leaves a held one to its worker, which sees the flag within
seconds. The reaper interrupts a turn whose job heartbeat is older than 30 s.

The turn stream is typed. `schemas/turn_events.py` defines the nine wire events (`snapshot`,
`text-delta`, `part`, `tool-result`, `usage`, `title`, `board`, `failure`, `done`) and `WireEvent`,
their discriminated union. `title` lands at turn start on a first exchange (the session and a
default-named project are named from the prompt alone, `agent/title.py`) and after the reply on a
drift check; `board` names a board the figure ranker added entries to, either tier, so the
frontend opens or flags that board's tab. The agent yields wire events plus signals only the sink reads (`History`,
`DelegationEnd`, `TitleProposed`, `Compacted`, `NewPart`, defined in `services/agent/turn_sink.py`);
`TurnSink` is the one fold over the message's parts and the only writer of `title` and `done`. A
failure's `message` is user-facing, built where the exception is caught (`loop.failure_message`),
so the frontend shows it as sent.

Report cell runs take the same shape: the api inserts a `report_runs` row (one running per
report, partial unique index) and a `cell_run` job, the worker runs the cells and lands each event
on the row and the outputs sidecar, and the reaper errors a stale job heartbeat.
