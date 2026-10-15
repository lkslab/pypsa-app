# The assistant

Where the assistant runs, where its instructions and knowledge come from, and how a turn flows.

## Where it runs

The assistant runs in both deployment modes. In local mode it is a subprocess the backend spawns
and supervises (`services/agent/local_process.py`), reached over a private Unix socket with the
same HTTP surface as the server-mode `agent` container. `services/agent/endpoint.py` says where it
is.

That process also hosts per-call execution. Runner owns both execution shapes: per-job transports
and per-call `runner.percall`. The backend reaches per-call execution through
`services/execution.py`, over HTTP to the agent. The agent is the one stateful tier, a single
replica.

## Instruction text

`src/agent/context/` is the assistant's whole instruction text, markdown instead of Python string
constants: a root `SYSTEM.md` (Bob's identity, the citation rule and the knowledge rules), one
`agents/<name>.md` per agent (YAML frontmatter plus the body), the skills under
`skills/<name>/SKILL.md` (`study` and `playground`, each a body and the `allowed-tools` toolsets
it brings), and the `fragments/<name>.md` that code renders with the values only it has
(`$placeholder`s: paths, workflow status, the tile, the landing state, the study's stage blocks,
monitor state). An agent's `mode` is `primary` (`bob`, the `default` and the only one; its
`tools:` names the toolsets it always sees), `nested` (the assistant's own nested agents, below:
the body is the instructions, `request_limit` the cap, while the typed input and output, the tools
and the dispatch tool stay in their module, which reads `TREE.nested(name)`) or `subagent` (main's
`delegate` primitive, the diagnostician). `src/agent/context.py`'s loader (`load_tree`, the
packaged `TREE`) parses and validates the tree at import, so a malformed file refuses to boot
instead of failing at first use; tests point `load_tree` at fixture trees under
`tests/fixtures/context/` instead, and read the words a test pins off the tree through
`tests/helpers/prompts.py`. The rule: every instruction text lives in the tree; tool docstrings,
tool results and errors, and dispatch-prompt field labels stay in code.

Two subagent mechanisms coexist on dev. `src/agent/subagents.py` is main's in-process primitive
(`define`, `register`, `run_subagent`, and the boot-time `verify_registry` check against the
context tree), whose one user is the diagnostician behind `agent/runs_tools.py`'s `diagnose_run`.
The assistant's other nested agents (`scoper.py`, `runner.py`, ...) run through
`src/agent/subagent.py`'s `run_nested`, a bridge onto the same delegation events, slots and tree
budget, and register in `src/agent/nested_agents.py` for the Context tab. Each converges onto the
one delegation path with its own slice.

## Bob

The assistant is one agent, Bob, and there are no modes to switch: his context adapts per request
to the turn's state and to the skills in effect. `src/agent/tools.py` holds the one module-level
`Agent`, whose `TOOLSETS` map every name `agents/bob.md`'s `tools:` or a skill's `allowed-tools`
may use to a toolset (two are filtered views that yield to their full toolset once both are in
effect: `analyse`, the run tools' results analyst alone, Bob's own; `figure`, the scripted
chart-of-your-own tools, the playground's; `study` holds the study skill's `promote_network`,
`show_assumptions` and `attach_figure`), and `_visible` is the one gate each is wrapped in: a tool
shows only while the turn has not halted and Bob's config or a skill in effect names its toolset,
with each tool's own `prepare` hook (project, exec, knowledge, stage) on top. The model loads a
skill with `load_skill` (`src/agent/skill_tools.py`, behind a halt-only gate), which adds it to
`TurnDeps.skills`, so its body joins the instructions and its tools show from the next step on.
The session's `AgentSession.skills` column is the whole skill set, nothing derives skills from
state: `open_spec` snapshots it into `TurnSpec.skills` and the turn request carries that. Every
change is a write: `services/agent/skills.py`'s `record_loads` unions in a turn's loads when it
completes, and a session opened from the playground tile is created with `playground` recorded
(its tile line has the model load the method). The study is in effect once loaded, and it closes
when its submission's networks are imported (`services/agent/handover.py` promotes them,
`Network.source_run_id`, and `close_study` drops the recorded load; only a later load reopens it).
The instructions are `src/agent/prompt.py`'s `compose`, re-read on every model request, which the
Context tab (`knowledge_docs.instructions_text`) renders through the same `instruction_blocks`:
Bob's root and body and the skill catalog, the project sentence (at the workflow's status), the
user's backends when there is a choice and his landing block, the body of every skill in effect,
then, with the study in effect, its manner, core and stage block (the chat block without a
project), with the playground the toy index, then the tile the chat was opened from, the session's
own instructions and the monitor notice. A skill loaded mid-turn therefore widens that same turn:
saying yes to a study, or asking how the merit order works, is answered by the next step of the
same reply.

Bob works from the landing state: a network in the project, a `specs.yaml` as context (filled by
the study, or the empty scaffold `ensure_specs` writes at session creation) and the project's
workdir. The turn carries that state as `ProjectDirInfo.networks` and `.specs`
(`services/agent/landing.py`'s `landing_state`, read in `turns._build_payload` so the resume turn
after a handover already lists the promoted networks; the same summary backs the agent's
`GET /agent/networks`, `solved` read per call off the record's output frames since pypsa's
`objective` never survives the record round trip), and `prompt.landing_text` renders it with a
State line (a study's results / the user's own network / no network yet). His own toolsets are the
scoper's dispatches, `analyse`, the network analyst's `plot_network`, the report tools (the `core`
toolset in `src/agent/tools.py`, see Findings below) and `src/agent/project_tools.py`'s floor
(`list_networks`, the clone tools, `read_file`). On the handover resume he dispatches
`analyse_results` on the run unasked (it needs the exec config, which a completed study implies);
in a session the user brought a network to he offers the basic network plots unless the first
message asks for them. The study skill brings the run tools, the artifact, check, bundle and
runner toolsets, upstream's dispatch toolset, the plot registry and its own `study` toolset; its
text is `skills/study/SKILL.md` (a short orientation) and the `study-manner`, `study-core`, `chat`
and `stage-*` fragments: the core is the specs contract of a project session, `chat` the block of
a session without a project (no Findings there), and one block per referee stage (post-oracle is
the failure path only: a passed submission closes the study before the next turn), so a turn reads
only the block for its stage. The backend computes the stage (`services/agent/stage.py`:
post-oracle once a bundle run completed, pre-bundle once the specs' pre-bundle keys are settled,
scoping otherwise) and passes it as `ProjectDirInfo.stage`; the toolsets' `prepare` hooks gate on
it (`submit_bundle` from pre-bundle; `promote_network`, `attach_figure` and the post-oracle
dispatches from post-oracle), and the artifact writes are checked at it.

The playground skill is for a user who wants a concept explained or a small what-if tried rather
than the project's networks read or a study built; its body is `skills/playground/SKILL.md` (the
teaching method and the toy script guide), its toolsets `toy` and `figure`, and the prompt carries
the toy index while it is in effect. Its tools are `src/agent/toymodel_tools.py` over the
knowledge submodule's `toymodels/` shelf (`src/agent_contract/knowledge.py`'s `toymodel_*`
loaders, path-guarded like the cards): `list_toy_models`, `open_toy_model` (card plus
`results.yaml` values), `read_toy_code`, `show_toy_figure` (a committed `figures/<id>.json` posted
as a scriptless project figure bundle, a live `custom-figure` chip), `run_toy_script` (a rerun
with changed knobs through `create_figure_impl`, regenerable; `figure_run.run_figure_script` takes
the knowledge root as an extra read-only path for the microVM, the host runtime reads it as-is),
plus `create_figure`/`regenerate_figure`; a toy chart that carries a point is filed with
`edit_report`. The Context tab serves `toymodels`, `toymodels/<slug>` and
`toymodels/<slug>/model.py`.

## Nested agents

Neither agent reads a card, queries a table, debugs a run or draws a figure itself: it dispatches
a nested agent as a tool and relays the typed brief. `src/agent/subagent.py` (`run_nested`) runs
every nested agent on the turn's model, tree budget and delegation slots, capped in requests, with
its tool calls pushed onto the turn's event queue tagged `agent`/`parent_id` between
`delegation-start` and `delegation-end` (so each run leaves an `agent_runs` row), which the
Context tab lists under the dispatching call; `src/agent/nested_agents.py` registers each one so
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
  dispatched in pre-bundle from the specs' `policy` key, the last scoping key, and at scoping only
  when the user raises a policy.
- `diagnostician.py` (main's `delegate` subagent behind `runs_tools.py`'s `diagnose_run`):
  `failed_jobs`, inspection, a dry-run-validated config fix, over `exec_tools.py`'s impls; never
  dispatches.
- `results_analyst.py` (`analyse_results`): reads the set's solved networks with pypsa through
  `workdir.py`'s `run_python`, has the app draw each of the four Results charts (or writes one as
  a `figure.json`) and stores it as a scriptless project figure bundle carrying its anchor name,
  returning the numbers, each chart's `::figure` directive and a `headline`/`gist` pair per figure
  the dispatching agent files in Findings as they are.
- `network_analyst.py` (`plot_network`, Bob's): charts one project network by id without the
  sandbox; it reads the network's summary over `GET /agent/networks` and has the app draw its
  standard figures through `POST /agent/networks/{id}/figures`, where
  `services/agent/network_charts.py` computes the payload off the record, `net-structure`
  (conversion graph), `net-capacity` (bars), and for a solved network `net-energy-flows` (sankey)
  and `net-dispatch` (`net-capacity-map` only on request, since the workspace opens the map lens
  on import), through `network_figures.draw_network_figure` and the figure templates, returning
  the figure plus a `summary` the analyst quotes; ad hoc charts go through
  `POST /agent/networks/statistics`, `n.statistics` by name with an app-side `resample`, capped,
  and `draw_figure`, which needs no exec config since only a regions file needs the checkout.
- `runner.py` (`compile_bundle`): the only writer of `bundle.yaml`, iteration 1 at pre-bundle and
  every later iteration, a diagnostician fix or a user's refinement or sensitivity; it reads
  `specs.yaml`, the topic, carrier and method cards the specs names, writes through the artifact
  back-channel, works down the referee's verdict and previews the fold through
  `GET /agent/bundle/preview`, so the bundle contract lives in its instructions and nowhere the
  consultant reads.

The consultant's own artifact writes are `specs.yaml` only (its free-form `notes` key carries
confirmed facts the runs must respect that no typed key holds), its self-check is `check_specs`,
and `submit_bundle` gates on the specs and bundle checks, never on Findings.

## Findings and submissions

Findings is the session's report (`AgentSession.report_id`, a `Report` row named "Findings",
created by the first write, `services/agent/session_report.py`): a plots-only best-of of the
charts the chat produced, kept by whichever agent is active through the `core` toolset
(`read_report`, `edit_report`, `save_report`, always visible, listed in `bob.md`'s `tools:`) over
the reports back channel (`routes/agent/backchannel/reports.py`). The model owns the markdown: the
document's shape (`### <headline>`, a gist, one chart directive) is taught in `SYSTEM.md` and
nowhere else, `edit_report` replaces one quoted snippet without an `updated_at` token, and
`save_report` rewrites the whole document against the latest token (a stale one returns a 409 with
the current copy). The first write locks the session row so two concurrent first writes create one
report. The rule `bob.md` and the tool docstrings carry: a significant new figure (an analyst's
charts, a `plot_network` chart, a toy chart that carries a point) goes in the same turn unasked,
said in one line; a nicer version of a chart already in Findings is offered as a swap and replaces
that finding on yes, never beside the old one. `agent/events.py` turns an `edit_report` or
`save_report` tool event directly into a `report-ref` event, which the turn stores as one part per
report (`turns._take_ref_part` dedupes by report id) and the frontend uses to refresh an open
report tab. There is no referee for Findings and no report artifact: `ARTIFACT_NAMES` is
`specs.yaml` and `bundle.yaml`.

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
submission. `GET /agent/runs/{id}` carries a failed run's log tail and a bundle run's submission,
every scenario with the network it produced and the scenarios the workflow reported failed, so the
analyst and diagnostician self-serve.

## Knowledge base

The knowledge base is the `src/pypsa_app/knowledge` submodule (private `lkslab/zygon-knowledge`),
shipped as `pypsa_app` package data and read in place at `settings.knowledge_path`. Bump the
gitlink to ship new knowledge content. Cards are re-read on every call, so edits under that path
are live. To work on a sibling `../zygon-knowledge` checkout instead, local mode sets
`KNOWLEDGE_DIR=<path>` (gitignored `.env`, read on the next `uv run pypsa-app`; in the Docker
stack the checkout must be visible at the same path in the `api` and `agent` containers), and the
Docker dev stack bind-mounts it over the submodule path through a gitignored
`compose/compose.local.yaml` that `make dev` layers on when present. The gitlink is still what
ships.

`src/agent_contract/knowledge.py` resolves cards under that root and the two research dispatches
(`src/agent/scope_tools.py`) are hidden when the turn carries no knowledge config. The Docker
image and the wheel refuse to build without the tree (`make knowledge` initialises it; CI uses the
`KNOWLEDGE_REPO_TOKEN` Actions secret), so unit tests never need it and point at
`tests/fixtures/knowledge` instead. The tree's layout is `topics/` (one card per topic, a
`models[]` section per model), `carriers/<book>/` (one card per technology or demand, two books,
not wired to topics: the scoper lists them on demand), `methods/`,
`data_quality/<model>/countries/`, `policy/` and `basemaps/`; `archive/` is never read
(`baselines/` is legacy, no longer read). There is no version marker: a topic is listed for a
model when it has a section for it, and everything outside `archive/` is usable.

## Turns

The api opens a turn (the streaming row commits first), hands the request to the agent
(`POST /turns`, 202), and the agent runs it detached, pushing numbered events to
`/agent/turns/{id}/push`. Events land in the turn log (Redis Streams, or memory in local mode), and
any api replica serves the SSE from it, resuming on `Last-Event-ID`. Cancel is a flag on the row
that the agent reads off its next push ack.

Report cell runs take the same shape: the api inserts a `report_runs` row (one running per report,
partial unique index), the agent runs the job detached and pushes to
`/reports/{id}/runs/{run_id}/push`, and the reaper errors a stale heartbeat.
