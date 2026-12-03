# The assistant

A per-project chat that reads the project's networks, runs analyses as code in the sandbox,
starts and watches runs, and writes reports and charts. Contributors: see
[dev/agent.md](dev/agent.md) for how it is built.

## What it can do

The assistant works through tools, grouped in families. A family shows up only while its
condition holds, so the list a session sees depends on the mode and the project.

| Family | Tools | Available when |
| --- | --- | --- |
| `exec` | run Python and shell, read, write and edit files, fetch cluster files, dry-run a workflow | execution is active |
| `runs` | start a run from a config, cancel a run, clone the workflow, read a run's status, monitor a run or clone | always |
| `reports` | read, edit and save a report | always |
| `charts` | create a chart | always |
| `networks` | list the project's networks | always |
| `knowledge` | list topics, read a topic card, data quality, a method or a carrier, list carriers, list the registry's models | the knowledge base is present |
| `policy` | policy coverage and policy queries | the knowledge base is present |
| `backends` | register a cluster from an ssh alias | local mode |
| `study` | settle or drop a spec, write, check and submit a bundle, close the study | the study skill is loaded |
| `skills` | load a skill by name | always |
| `subagents` | `delegate` | a registered subagent's requirements hold |

`delegate` hands a failed run to a specialist, which diagnoses it and applies a config fix
checked by a dry run; it is available while execution is active.

It also hands a study bundle to a reviewer. Before submitting, the assistant checks the bundle,
then the reviewer reads the workflow checkout, dry-runs the config and checks the cited cards. Each
finding is blocking or advisory. The assistant either fixes a blocking finding or argues it to you
with the evidence; both end in another review, and a blocking finding blocks submission until a
review clears it. It shows you the bundle with the review's summary, and submits only on your yes.
A bundle changed after its review needs a new one. A deployment without
execution has no reviewer, so its bundles are submitted unreviewed.

The assistant asks its questions as cards, in any project chat: one batch of up to five,
each a choice, a number or free text, with a default where the card or the profile gives
one. While scoping a study, a card for a required study setting shows its place among them.
You answer every question on its card, and every choice has a free row for your own answer.
Leave a question empty if you cannot answer it; the assistant sees it as unanswered. Send the
cards and your answers reach the assistant as text on the next turn; anything the cards do not
cover you can type in your own words. Before it submits a bundle, it asks for your
confirmation the same way.

Beside a reply, the assistant may point at one figure that carries the reply's point, and never
twice at the same one in a session. Say "no charts" and it stops for the rest of the session.

A report can carry a figure the typed charts cannot draw. Ask the assistant for one and it
writes the image into the project with Python, under `figures/`, and embeds it as
`![caption](figures/plot.png)`; you can write the same line for any image in the project. A
relative path resolves against the report's project directory, and the image displays inline
under the project's access rules. PNG, JPEG, GIF and WebP display; an SVG still downloads,
and an absolute `https://` image renders as before. A missing file shows as a broken image
with its caption.

Files that live only on a compute cluster are visible to the assistant. It reads one of
up to 1 MiB without asking, fetching it to the project on the way. Larger files and whole
directories it fetches on purpose with `fetch_files`; a big fetch runs in the background
and shows as `filling` with its progress, and `fetch_files` can first re-index the cluster
listing.

## Choosing the model

A session runs on one model, which also serves its titles and subagents, chosen from the
instance's curated catalogue. The settings page lists the catalogue and tests the
connection. An instance configured through the environment syncs the catalogue once at boot
while it is empty, so it is ready without an admin opening the settings page.

## The knowledge base

The knowledge base holds topic cards, carriers, methods, per-country data quality and the
policy registry. The cards form a registry: model-free general cards plus one directory per model
with its manifest and model cards. It ships inside the wheel and the image. The api reads the
manifests (model listing, project creation, settings validation) and the worker reads the cards.

Each project is bound to the instance's `DEFAULT_MODEL` at creation, and the Projects page
`Model` select preselects it. The model is picked in chat, before the first clone (see below). The knowledge tools are
offered whenever the base is present. In a project bound to a model, the card index lists every
general card and marks the ones the model has no section for (`[no <model> section]`), and
reading such a card returns the general concept with a one-line note. A project bound to no model, or a
chat outside any project, takes the general-only path: the index and `list_topics` read the general
tree, `get_data_quality` and `get_input_figures` say no model is bound, and the study gate stays
closed. `list_models` returns the registry with each model's card metadata, pinned ref, card
counts and which one is the default, so the assistant can say which models exist and which fits.

### How a project's model is chosen

A new project's directory is empty until the assistant clones a workflow into it, and the clone
settles the model:

- **In chat.** With one registered model the assistant clones it at once. With several, it clones
  at once when your message names a registered model or the bound default clearly fits; otherwise
  it lists the models with the default marked, asks, and clones once you answer.
- **Escape hatches.** The clone takes a ref, to check out another branch or commit of a
  registered model, or a raw http(s) git URL, which binds no model and leaves only the general
  knowledge.
- **The rebind window.** The first clone request may change the project's model. After that the
  model is fixed and a clone naming a different one is refused.

## Configuration

The model connection and agent limits below apply in both modes, described in
[configuration.md](configuration.md). The model connection is a stored setting, written from the admin page's Models tab (server mode), the settings page (local mode) or `pypsa-app manage settings set`. A variable set in the environment pins its field, and the write is refused. In server mode the catalogue is synced at boot, and the Models tab lists it and tests the connection. Local defaults for the limits are looser: 60 tool
calls (`AGENT_TOOL_CALL_BUDGET`), 600 s per exec call, 1800 s per turn and 256 KiB of output.

- `AGENT_LLM_API_KEY` and `AGENT_LLM_BASE_URL` for the model provider.
- `AGENT_TURN_TIMEOUT` for the limit on one turn, and `AGENT_TOOL_CALL_BUDGET` for its tool calls.
- `AGENT_EXEC_TIMEOUT`, `AGENT_EXEC_OUTPUT_CAP`, `AGENT_EXEC_PYTHON` and `AGENT_DRYRUN_TIMEOUT` for execution calls.
- `AGENT_SUBAGENT_MODELS` (server mode only) to run a subagent on another model than the session's; it maps a subagent name to a model id from the catalogue.
- `KNOWLEDGE_DIR` points the assistant at a registry root, from a checkout of the knowledge base, instead of the bundled one; in server mode the path must be visible in both the `api` and `worker` containers.

### Tracing

The assistant can export OpenTelemetry traces: one `turn` span per assistant reply, tagged with the
session and message id, with pydantic-ai's model request and tool spans beneath it, over OTLP/HTTP.
Export needs both a `TELEMETRY_LEVEL` other than `off` and an OTLP endpoint
(`OTEL_EXPORTER_OTLP_ENDPOINT`). The endpoint alone sends nothing, and `off` (the default) exports
nothing whatever the endpoint says.

| Level | Sends |
| --- | --- |
| `off` | Nothing. |
| `metadata` | Span names, timings, token counts, tool names, the keyed user and project hashes (`pypsa_app.user_hash`, `pypsa_app.project_hash`) and exception types only. No prompts, tool arguments, tool results, message content or exception messages. |
| `content` | Everything in `metadata`, plus prompts, tool arguments and results, message content and full exception text. |

The user and project hashes are keyed with `TELEMETRY_SALT`, which is required for `metadata` and
`content`; use a distinct secret value per instance. The raw ids are never exported.

`content` suits only an instance whose users know their conversations are exported.

To send traces to a receiver that requires a bearer token (the testbench console's
`TESTBENCH_RECEIVER_TOKEN`), set the standard
`OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer%20<token>`.
