# testbench

An OTLP trace console for [pypsa-app](https://github.com/PyPSA/pypsa-app), plus its headless
evals harness. A standalone `uv` project, no dependency on pypsa-app itself: the evals harness
talks to a running pypsa-app instance over its public HTTP API, and the console receives the
app's OTLP/HTTP spans into its own SQLite file.

The `testbench.evals` package (exposed as `testbench evals`) drives the assistant through simulated
users: personas of four kinds (someone who wants a concept explained, someone asking how the
app works, someone who brought their own network, someone who wants a study run) play an
interview each against a real session, in parallel, and every interview's dialog, figures,
Project report and metrics are recorded. A batch can launch its own app instance on its own
data dir, so every session is afterwards browsable in the app itself (`testbench evals browse`).

## Setup

```bash
uv sync --extra dev
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy testbench
```

Python >=3.13, pinned in `.python-version`.

## Configuration

All settings are environment variables with the `TESTBENCH_` prefix, loaded by `testbench.config.BenchConfig`.

| Variable | Default | Notes |
|---|---|---|
| `TESTBENCH_APP_URL` | `http://localhost:8000` | Base URL of the pypsa-app instance under test |
| `TESTBENCH_APP_USER` | unset | Server-mode login only; set all three of user/email/password or none |
| `TESTBENCH_APP_EMAIL` | unset | |
| `TESTBENCH_APP_PASSWORD` | unset | |
| `TESTBENCH_WORKFLOW_URL` | `https://github.com/PyPSA/pypsa-eur` | Workflow repo the harness provisions per project |
| `TESTBENCH_WORKFLOW_REF` | unset | Optional ref/branch/tag of the workflow repo |
| `TESTBENCH_ASSISTANT_MODEL` | unset | Session model override; unset uses the instance default |
| `TESTBENCH_ASSISTANT_BASE_URL` | unset | `--launch`: the OpenAI-compatible endpoint the launched app's assistant is pointed at |
| `TESTBENCH_ASSISTANT_API_KEY` | unset | `--launch`: its key |
| `TESTBENCH_ASSISTANT_MODELS` | unset | `--launch`: comma-separated model ids to enable, the first the default |
| `TESTBENCH_ASSISTANT_FROM_DATA_DIR` | `~/.local/share/pypsa-app` | `--launch` without the three above: the app data dir whose assistant connection is copied (what `pypsa-app` serves by default) |
| `TESTBENCH_SIM_MODEL` | `claude-sonnet-4-5` | Model driving the simulated user |
| `TESTBENCH_SIM_BASE_URL` | `https://api.anthropic.com/v1/` | OpenAI-compatible endpoint for the sim model |
| `TESTBENCH_SIM_API_KEY` | unset | API key for the sim endpoint; unset, a launched batch drives the sim (and the judge) from the assistant's own provider and default model |
| `TESTBENCH_JUDGE_MODEL` | unset | The review's judge model on the sim endpoint; unset, the sim model |
| `TESTBENCH_RESULTS_DIR` | `<testbench project>/results` | Where batch outcomes are written (`tools/testbench/results`, whatever the cwd) - gitignored, never committed |
| `TESTBENCH_TURN_TIMEOUT` | `900` | Seconds to wait for one assistant turn |
| `TESTBENCH_RUN_TIMEOUT` | `14400` | Seconds to wait for a submitted run to finish |
| `TESTBENCH_SIM_TIMEOUT` | `240` | Seconds to wait for one sim-user reply |
| `TESTBENCH_WORKFLOW_TIMEOUT` | `600` | Seconds to wait for project workflow clone |
| `TESTBENCH_POLL_INTERVAL` | `5` | Seconds between polls (workflow, run, resume) |
| `TESTBENCH_MAX_TURNS` | `16` | Cap on interview turns before the harness gives up |
| `TESTBENCH_MAX_ORACLE` | `2` | Cap on oracle/run cycles per interview |
| `TESTBENCH_TOKEN_CAP` | `4000000` | Cap on consultant input+output tokens per interview |
| `TESTBENCH_DATA_DIR` | `~/.testbench` | Where the console keeps its SQLite file |
| `TESTBENCH_HOST` | `127.0.0.1` | Host the receiver/console binds to |
| `TESTBENCH_PORT` | `4318` | Port the receiver/console binds to |
| `TESTBENCH_RECEIVER_TOKEN` | unset | Set, `POST /v1/traces` requires `Authorization: Bearer <token>`; unset, the receiver is open (the localhost default) |
| `TESTBENCH_INSTANCE_SALT` | `testbench-local` | `TELEMETRY_SALT` for instances the console launches (`testbench up`, `--launch`); they run at `TELEMETRY_LEVEL=content` |
| `TESTBENCH_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Comma-separated proxy addresses uvicorn trusts `X-Forwarded-*` headers from |
| `TESTBENCH_RETENTION_DAYS` | unset | The sweep deletes spans older than this many days; unset keeps everything |
| `TESTBENCH_SWEEP_INTERVAL_S` | `3600` | Seconds between sweeps (the first runs at startup) |
| `TESTBENCH_APP_SERVICE_NAME` | unset | The app's OTEL `service.name`; set, the sweep deletes that service's sessions the admin list no longer holds |
| `TESTBENCH_APP_COMMAND` | `uv run pypsa-app` | Command `testbench up`, `testbench evals run --launch` and `testbench evals browse` start the app with, run from `TESTBENCH_APP_REPO` (split with shlex) |
| `TESTBENCH_APP_REPO` | the repo root | The pypsa-app checkout the app is started from (its `.env` and static bundle) |
| `TESTBENCH_APP_BOOT_TIMEOUT` | `180` | Seconds to wait for a launched app to answer `/api/v1/version/` |
| `TESTBENCH_REPO_URL` | unset | Git URL of the pypsa-app repo `pr` triggers fetch `refs/pull/<N>/head` from |
| `TESTBENCH_REPO_TOKEN` | unset | Its access token, passed to git through a one-shot credential helper (never in argv, the store or API responses) |

Auth (`app_user`/`app_email`/`app_password`) is all-or-nothing: a partial set raises at load.

### Cost

The app's ledger supplies the assistant's and the run's compute cost; the testbench reads
those amounts from the session view and the run status and prices none of it itself. Set the
assistant model prices and the backend core-hour rate in the app's billing settings
(`PYPSA_APP_BILLING_*`). You set the sim and judge token rates on the console's Triggers page
(Settings): one row per configured sim and judge model (one row when they are the same model),
four rates each, in EUR per million tokens. The batch records what was charged on its
manifest, so there is no what-if override.

- `TESTBENCH_CORE_HOUR_EUR` is gone: compute cost is the app's ledger amount, priced by the
  backend's core-hour rate in the app's billing settings.
- A resource with a zero price (a model, or a backend core-hour rate) makes the EUR cap inert
  for it and appears in the digest's unpriced line.
- The testbench refuses a batch against an instance whose billing currency is not EUR.
- With gating on, the testbench account's wallet needs its hard limit off, or a monthly credit
  sized for the schedules; otherwise the app refuses a batch as `budget` without a named cause.

## Deployment

`testbench serve` can run as a shared console (for example testbench.pypsa.org) next to a
pypsa-app instance.

**Environment.** Set `TESTBENCH_HOST`/`TESTBENCH_PORT` to the address the proxy reaches,
`TESTBENCH_APP_URL` to the app, `TESTBENCH_DATA_DIR` to persistent storage, and
`TESTBENCH_RECEIVER_TOKEN` (below). The settings table lists the rest.

**Image.** Pull `ghcr.io/lkslab/pypsa-app-testbench` (tagged per branch, sha and release like
the app image), or build from `tools/testbench` (the root `.dockerignore` excludes `tools/`):
`docker build -t testbench tools/testbench`. Run it with a volume on `/data`. The image holds
git, node and uv so `pr` triggers can fetch a PR head, build its frontend and launch it; the app
source itself arrives at run time. It sets `TESTBENCH_DATA_DIR=/data`, `TESTBENCH_RESULTS_DIR=/data/results`
and `TESTBENCH_HOST=0.0.0.0`, and serves on port 4318.

**Reverse proxy.** The console has no login of its own. Put a reverse proxy with SSO in front of
`/` and `/api/*`. Exempt `/v1/traces` from SSO: the app's exporter cannot sign in, so the receiver
is gated by the bearer token instead. Point the proxy's health check at `/healthz`, which answers
200 while the span store works and 503 otherwise. Add the proxy's address to
`TESTBENCH_FORWARDED_ALLOW_IPS` so `X-Forwarded-*` headers are trusted.

**Receiver token.** Set `TESTBENCH_RECEIVER_TOKEN` to a long random value and give the app the
same value through the standard OTLP header (see the app-side settings below). Without a token the
receiver accepts any POST.

**App account.** Set `TESTBENCH_APP_USER`, `TESTBENCH_APP_EMAIL` and `TESTBENCH_APP_PASSWORD` to an
admin service account. The session list then merges the app's admin list (every user's sessions)
with span-derived rows, so a real user's session shows with its hashed owner and project while its
messages stay only in spans. Without admin rights the console falls back to the account's own
sessions.

**Retention and the deletion sweep.** A sweep runs at startup and every `TESTBENCH_SWEEP_INTERVAL_S`.
With `TESTBENCH_RETENTION_DAYS` set it deletes spans older than that many days. Batch and interview
evidence is kept, as eval data. With `TESTBENCH_APP_SERVICE_NAME` set it also deletes the sessions
of that OTEL `service.name` that are no longer in the app's admin list, so a session deleted in the
app disappears from the console on the next sweep. It never touches sessions from other service
names, and deletes nothing when the admin list is unavailable (no admin rights, or the app is
down). Unset, no session is deleted for being gone from the app.

**App-side settings.** On the app instance set `TELEMETRY_LEVEL` (`off` by default; `metadata` or
`content`), `TELEMETRY_SALT` (required for either, a distinct secret per instance),
`OTEL_EXPORTER_OTLP_ENDPOINT` to the console's address and
`OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer%20<token>`. Set `OTEL_SERVICE_NAME` to the value
of `TESTBENCH_APP_SERVICE_NAME`. `content` is for an instance whose users have been told; what each
level sends is in `docs/assistant.md`.

## What the target instance needs

- An assistant model configured (server mode: env-level model config; local mode: instance default).
- The assistant's knowledge base reachable (fetched in place on first tool use).
- `pixi` available in the snakedispatch/local-run container, so a run can execute `--until results`.
- Auth on (server mode) or off (local mode) - the harness works against either, unchanged.

The harness never touches the target's filesystem or database: HTTP only, cookie login in
server mode, no auth header in local mode. Sessions and projects it creates are evidence and
are never deleted by the harness.

## CLI

```bash
uv run testbench evals list [--kind K,...]             # one line per packaged persona
uv run testbench evals run [--kind K,...] [--only KEY,...] [--n N] [--until bundle|results]
                        [--workers 4] [--study-workers 1] [--launch | --base-url URL]
                        [--port P] [--run-concurrency 1] [--keep-up] [--review]
                        [--no-console] [--console-port P] [--project-id UUID]
                        [--seed SEED] [--batch ID] [--results DIR]
uv run testbench evals review BATCH [--only NAME,...] [--judge-model M] [--force] [--base-url URL] [--results DIR]
uv run testbench evals browse BATCH [--port P] [--open]
                        [--no-console] [--console-port P] [--results DIR]
uv run testbench serve [--host HOST] [--port PORT]      # run the console alone
uv run testbench up [--host HOST] [--port PORT] [-- APP_ARGS...]  # console + a launched app
```

### Console

`testbench serve` starts the console alone: an OTLP/HTTP receiver plus its read API, listening on
`TESTBENCH_HOST`/`TESTBENCH_PORT` (default `127.0.0.1:4318`). Point an already-running app at it with
`OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318` (or the flagged host/port).

`testbench up [-- APP_ARGS...]` starts the console and, alongside it, launches `TESTBENCH_APP_COMMAND`
(default `pypsa-app`) with `APP_ARGS` passed through verbatim and
`OTEL_EXPORTER_OTLP_ENDPOINT` set to the console's own endpoint - e.g.
`testbench up ~/my-study --no-browser` runs `pypsa-app ~/my-study --no-browser` with its traces
pointed at the console. `--host`/`--port` override `TESTBENCH_HOST`/`TESTBENCH_PORT` for this
invocation, for both the console and the endpoint the app is launched with. The app is started
first, then `up` blocks running the console; on a clean stop or `KeyboardInterrupt` it
terminates the app (killing it if it hasn't exited within 10s) and reports the app's own exit
code on stderr. The app is never restarted if it exits early. Exit code: `0` after a clean
shutdown, `2` on a config error (e.g. an invalid `TESTBENCH_PORT`).

| Variable | Default | Notes |
|---|---|---|
| `TESTBENCH_DATA_DIR` | `~/.testbench` | Where the console keeps its SQLite file |
| `TESTBENCH_HOST` | `127.0.0.1` | Host the receiver/console binds to |
| `TESTBENCH_PORT` | `4318` | Port the receiver/console binds to |
| `TESTBENCH_APP_COMMAND` | `uv run pypsa-app` | Command `testbench up` launches to run pypsa-app alongside the console, from `TESTBENCH_APP_REPO` |
| `TESTBENCH_REPO_URL` | unset | Git URL of the pypsa-app repo `pr` triggers fetch `refs/pull/<N>/head` from |
| `TESTBENCH_REPO_TOKEN` | unset | Its access token, passed to git through a one-shot credential helper (never in argv, the store or API responses) |

**PR triggers.** A trigger of kind `pr` stores a PR number and has no schedule, so it only runs on
"Run now" and the Triggers page refuses it (409) while `TESTBENCH_REPO_URL` or `TESTBENCH_REPO_TOKEN`
is unset. It is one-shot: each press fetches the PR's current head and runs it, reusing finished
trials whose keys match; the console does not watch the PR for pushes. The fetch goes into one
bare clone under the data dir, and the head is checked out in a worktree named by PR and short sha.
In that worktree the console runs `npm ci` and `npx vite build` in the app frontend, then
`evals run --launch` against it; build output and launch errors land in the batch's stderr tail.
The worktree is removed after the batch, the bare clone stays. All of this runs in the console's own
container, so the image needs git, node and uv.

### API routes

This phase's routes, all under the console's own base URL:

- `POST /v1/traces` - the OTLP/HTTP trace export endpoint apps send spans to.
- `GET /api/sessions` - the merged session list (`?batch=`, `?status=` filters).
- `GET /api/sessions/{session_id}/turns` - a session's turns.
- `GET /api/sessions/{session_id}/turns/{message_id}/spans` - a turn's span tree.
- `GET /api/sessions/{session_id}/turns/{message_id}/prompt` - a turn's `PromptDocument`.
- `GET /api/spans/{span_id}` - one span's detail.
- `GET /api/prompt-diff?a=&b=` - the diff between two `<session_id>/<message_id>` refs' prompts.
- `GET /api/sessions/{session_id}/live` - an SSE stream of a session's spans as they arrive.

### Evals

`testbench evals list` prints the packaged persona pool, one line per persona: `kind`, `key`,
`topic`, `country` (`-` when a kind has none), and `scripted` (a followup-authored late stage)
or `-`. `--kind` narrows it.

#### Personas

One YAML file per kind under `testbench/evals/personas/`, read in kind order:

| Kind | Who | Setup | Tile | Turn cap |
|---|---|---|---|---|
| `concept` | wants an energy-system idea explained | a fresh project | `playground` | 6 |
| `app` | a new user asking how the app works | a fresh project | none | 6 |
| `network` | brought a PyPSA network (`network:`, a path under the app repo), wants it read | the file uploaded before the first turn | `import-network` | 10 |
| `study` | wants a study built and run (the original interview candidates) | the workflow cloned | the topic | `TESTBENCH_MAX_TURNS` |

Every persona has a `situation`, an `opener`, `hidden_details` it reveals only when asked and
a `goal` the review scores against; `must_not` lists what the assistant should not do, and an
entry of the form `tool:<name>[:<args substring>]` is also checked mechanically by the metrics
(`tool:load_skill:study` flags a concept chat that loaded the study skill). `seeded: true`
makes the opener quote the landing tile's sentence (what a user who clicked the tile sends; a
study template draws it per variant), `max_turns` sets the cap. A study persona keeps its `topic`,
`country` and optional `followup`; the others need a `slug`. The sim's instructions come from
one template per kind (`testbench/evals/sim.py`); every kind ends its interview with the single
word DONE, a study also says CONFIRMED to the plan.

A persona also carries `tier: regression | capability` (default `capability`; promoting a case
is a one-line edit) and an `expect` block of outcomes read back through the app's API after the
interview: `stage` (`scoping`, `bundle`, `run`, `results`), `report`, `charts`, `max_charts`,
`bundle_verdict`, `run_submitted` and `hidden_asked`, plus the `must_not` rules above. A case
passes when every expectation holds; an expectation `--until bundle` makes unreachable is
`skipped`, and `hidden_asked` without fidelity data is `unknown`, which fails the case.

#### `testbench evals run`

Drives a batch of simulated interviews, chat kinds and studies alike:

- `--kind` restricts to a comma-separated list of kinds; `--only` to persona keys, names
  (`concept-merit-order`) or topics; an unknown entry is a config error (exit 2). `--n` caps
  the count, in file order.
- `--until bundle` (the default) stops each study once its bundle is submitted, without
  waiting for a run verdict; `--until results` runs it through to the verdict and the open
  stage (a pypsa-eur run per study, ~45 minutes each on a laptop).
- `--workers` bounds the concurrent chat interviews, `--study-workers` the concurrent
  studies; every interview shares one `AppClient` and one `SimUser`.
- `--launch` boots a fresh local-mode app for the batch (`TESTBENCH_APP_COMMAND` from
  `TESTBENCH_APP_REPO`, on `--port` or a free one, data dir `results/<batch>/app`, output in
  `results/<batch>/app.log`, `RUN_CONCURRENCY` from `--run-concurrency`), points its
  assistant at `TESTBENCH_ASSISTANT_*` (or the connection the app's own data dir holds), switches
  its SQLite file to WAL and drives the batch against it. The data dir is the batch's
  evidence: `testbench evals browse` boots the app on it again. `--keep-up` leaves the app
  serving after the batch until Ctrl-C. `--base-url` instead drives a running app (local or
  server mode; the default target is `TESTBENCH_APP_URL`), whose own assistant settings are left
  alone.
- `--project-id` points every interview at one existing project, skipping per-interview
  project and workflow creation (used for a workflow cloned out of band).
- `--batch` names the batch (and its results directory); default `%Y%m%d-%H%M%S` (UTC).
- `--seed` overrides the batch id in the per-interview seed string only - the results
  directory still uses `--batch` (or the timestamp), so a replay under a fresh batch id can
  still draw the same study closures as an earlier one. Default: the batch id itself,
  matching zygon's convention (see "Porting notes" below).
- `--trials N` runs each persona N times; the trial index is part of the trial key, so repeats
  stay separate trials and give pass^k.
- `--reuse` skips a trial already recorded under the same key (persona, pins, trial
  index) within `--reuse-days` (default `TESTBENCH_REUSE_WINDOW_DAYS`, 7), unless it was
  `infra`; the interview is recorded as reused.
- `--review` judges each interview as it finishes (see `testbench evals review`) and posts the
  review into the app as a report beside the project's Project report; a launched batch
  also writes `capability.md` first, the judge's ground truth for an `app` persona.
- A launched batch also runs the console beside the app (`--no-console` to skip it): the
  app's turn spans are pointed at it, so every turn's trace, prompt and token counts show
  in the console's Session page while the batch runs, and its span store and the batch tables
  live in one SQLite file under `TESTBENCH_DATA_DIR`, shared by every batch. The console listens on
  `TESTBENCH_PORT` when that is free, else a free port (`--console-port` pins one), and proxies
  the batch's app. Its Chat tab renders text and tool pills; the app's charts it names and
  links into the app's figure gallery, since drawing them is the app frontend's job.
- `--results` overrides `TESTBENCH_RESULTS_DIR` for this invocation.

Exit code: `0` when no regression-tier trial failed its expectations (`passed is False`; so
`0` until a persona is promoted), `1` otherwise, `2` on a config
error (bad `--only` entry, invalid `BenchConfig` env, `--launch` without assistant settings
or without a built frontend bundle).

#### `testbench evals review BATCH`

An offline pass over a finished batch's evidence files, so an old batch can be re-judged
with a new rubric or model without an app. For every interview the judge (`TESTBENCH_JUDGE_MODEL`
on the sim endpoint, temperature 0) reads the persona (situation, goal, hidden details,
must-nots), the capability sheet, `dialog.jsonl` with every tool call, `project_report.md` with each
chart's digest (series, points, ranges, empty or not - never the data), the artifacts and
referee verdicts, and the metrics, then scores one rubric per kind (`testbench/evals/review.py`,
criteria on anchored 1-5 scales) and writes `review.json` and `review.md`: goal met or not,
the scores, issues anchored to a turn and a quote, how the hidden details were handled, and a
short narrative. `--base-url` posts (or, on a re-judge, replaces) each review as a project
report `Review: <interview>` in that running app. `--only` narrows, `--force` re-judges,
`--judge-model` overrides the model. `summary.json` and `index.html` gain the goal-met verdict
and the mean score per interview.

#### `testbench evals browse BATCH`

Boots the app on a finished batch so every session can be opened in the app's own UI: the
chat with its live charts at `/projects/<id>`, the Project report under the project's
reports, the figure gallery, the Context tab. It boots the batch's own data dir, which
refuses to start on a build whose alembic revision differs from the one that wrote it.
`index.html` is rewritten with the live port; `--open` opens it. The console comes up
beside the app as for a run (`--no-console` to skip it), serving the testbench data dir's recorded spans.
Blocks until Ctrl-C.

### Retrieval evals

`testbench evals retrieval` measures how well the assistant finds and cites knowledge
cards. Gold cases live beside the cards in the app repo (`models/<id>/gold/` and `general/gold/`
in the knowledge registry, package data of the `knowledge` package); the testbench never imports the app. It runs `python -m knowledge.gold_set`
against `TESTBENCH_APP_REPO` and scores against the exported card anchors (the model's pin). A registry
query's technology matches through the exported taxonomy aliases, as `query_policy`
resolves it.

**Case format.** One case has an `id`, a `model` (the gold set's model, `--model`, default
`pypsa-eur`), a `kind` (for example `lookup`; kinds starting `registry` score `query_policy`
calls instead of card opens), a `tier` (`regression` or `capability`), a `question`, the
gold `cards` (`kind/id`), `must_not` cards, `facts` (a claim tied to a card), `units` and
registry `queries`. The `knowledge` package owns the format and its validation.

**Scoring layers.** Each case runs single-turn over HTTP.

1. Cards: recall (gold cards opened), precision (opened cards that are gold), no must-not
   card opened, no enumeration. Opening more than 12 distinct cards counts as enumerating
   the cards (`ENUMERATION_LIMIT`) and fails the case.
2. Citations: answers cite cards as `[kind/id@anchor]`; ghost citations (cards never
   opened or unknown anchors) and uncited fact cards fail the citation expectation.
3. Answer judge (diagnostic, `--no-judge` to skip): pass, fail or unknown. It does not
   gate the trial.

Layers 1 and 2 are `ExpectationResult`s (`cards`, `citations`), so `digest.md` and the
regression gate work unchanged.

**CLI.**

```
testbench evals retrieval [--launch | --base-url URL] [--tier regression|capability|all]
    [--case-kind K,..] [--only ID,..] [--trials N] [--workers N] [--no-judge] [--batch NAME]
testbench evals compare BASELINE CANDIDATE [--aa BATCH] [--results DIR]
```

**Compare.** `evals compare` takes retrieval rows on the case ids present in both batches
and lists cases found in one only. It prints one table per tier and per case kind (pass
rate, recall, precision, citation pass rate, judge pass rate, tokens, tool calls, cards
opened, wall seconds) with delta, noise floor and whether the delta clears it, and writes
`results/<candidate>/compare-<baseline>.md`. The header warns when the gold digests or
assistant models differ. The floor comes from `--aa` (a repeat batch of the baseline), else
from the baseline when it has at least two trials of a case. For rates it is
pass@1 minus pass^k in points; for continuous metrics it is the half-width of the 90%
bootstrap interval. Without repeats the floor is `n/a` and nothing clears.

**Decision rule.** The last line is `adopt: yes|no`. Adopt when recall mean or citation
pass rate rises by at least 0.05 on any tier and clears its floor while no accuracy
metric (pass, recall, precision, citation) falls beyond its floor. Also adopt when mean
tokens fall by at least 30% and no accuracy metric falls beyond its floor.

**Baseline runbook.**

1. Set `TESTBENCH_ASSISTANT_*` and `TESTBENCH_JUDGE_MODEL`.
2. For each of three assistant model tiers, run
   `testbench evals retrieval --launch --tier all --trials 3 --batch baseline-<tier>`.
3. Read each batch's `digest.md`.
4. Promote about 20 stable cases to `tier: regression` in one PR.
5. Post the batch ids to the epic.
6. An arm is a commit: run the same command at the candidate commit, then
   `testbench evals compare baseline-<tier> <candidate-batch>`.

### Results layout

The directory holds evidence files only. Which interviews belong to a batch, and their
status, expectation results and judge verdicts, live in the SQLite store (`config.db_path`).

```
results/<batch>/
├── manifest.json     # the batch: args, kinds, the app build (sha, alembic revision,
│                     # knowledge pin), assistant and sim models, the port it ran on
├── app/              # the launched app's data dir (--launch): the browsable evidence
├── app.log           # its output
├── console.log       # the console's output
├── index.html        # one row per interview, links into the app
├── capability.md     # what the app can do, from app_facts.md plus a live instance's tiles,
│                     # tools and nested agents (--launch with --review)
├── summary.json      # the batch roll-up, see below
├── digest.md         # per-tier pass rates (90% bootstrap interval), pass^k, sim-error and
│                     # infra counts, cost per pass, a per-case table, under a character budget
└── <name>/
    ├── outcome.json  # this interview's Outcome, metrics included, see below
    ├── dialog.txt    # the full user/consultant dialog, plain text
    ├── dialog.jsonl  # one TurnRecord per assistant turn: user text, reply, tool calls
    │                 # (with agent and parent), chart count, tokens, seconds
    ├── driver.log    # timestamped driver log lines for this interview
    ├── project_report.md  # every report the session's messages link, one `## <name>`
    │                      # section each; absent when none was linked
    ├── artifacts/    # specs.yaml, bundle.yaml - the study's, whichever are set
    ├── figures/      # one <entry>/{figure,meta}.json per chart part (chart-<n>)
    │                 # and per resolved chart-ref board figure; meta is {kind, title}
    ├── persona.json  # the persona as it ran
    ├── review.json   # the review, with review.md beside it (--review, `evals review`)
```

`<name>` is `<batch>-<persona name>`: `<kind>-<key>` for a chat kind,
`<key>-<country, lowercase>` for a study - the same name the interview's session and its
`eval-<name>` project are created under, so the app's project list reads as the batch index.

### Outcome schema (`outcome.json`)

One `testbench.evals.outcome.Outcome` per interview:

| Field | Meaning |
|---|---|
| `name`, `batch`, `kind`, `key`, `topic`, `country`, `tile` | Identity - `key` is the persona's slug (a study's topic when it has none), `tile` the landing tile the session opened from |
| `assistant_model` | The session's model, if the instance reports a non-default one |
| `session_id`, `project_id`, `report_ids` | The session and project this interview ran in, and the reports its messages linked |
| `status` | See "Status vocabulary" below |
| `error` | The exception repr when `status` is `infra`, else `null` |
| `turns_used` | User turns sent (a resume's own reply is not a turn) |
| `bundle_produced` | Study: whether a `submit_bundle` tool call ever dispatched a run |
| `runs` | Study: one `RunRecord` per oracle run: id, terminal run status, parsed verdict, wall time |
| `charts` | `chart` and `chart-ref` parts produced over the interview |
| `checks` | Study: one `StudySnapshot` (stage, bundle review findings, `dry_run_ok`, `review_current`; or `null`) per stage - `scoping`, `pre-bundle`, `post-oracle` |
| `closure` | Study: the late-stage persona drawn: `satisfied`, `explore`, `rerun-replace`, `rerun-compare`, `scripted`; `satisfied` for every other kind |
| `post_result_turns` | Study: user turns sent after a pass verdict's results were presented |
| `wall_seconds` | Wall-clock time for the whole interview |
| `tokens`, `sim_tokens` | Consultant and sim token totals |
| `metrics` | `Metrics`: turns to DONE, whether the cap was hit, tool calls by name and by agent, tool errors, errored turns, charts, chart lines in the Project report, `must_not` tool-rule hits, reply length, tokens - everything countable without a model |
| `review_report_id` | The project report the review was posted as, when it was |

### Summary schema (`summary.json`)

One `testbench.evals.outcome.Summary` per batch:

| Field | Meaning |
|---|---|
| `batch` | The batch id |
| `interviews` | `name -> status` for every interview in the batch |
| `counts` | `status -> count` |
| `tokens`, `sim_tokens` | Consultant and sim token totals, summed over the batch |
| `tiers` | `tier -> {passed, failed, sim_error, infra}`; `sim-error` and `infra` stay out of passed and failed |
| `rows` | One `InterviewRow` per interview: kind, tier, pass and reuse, status, turns, wall, tokens, project/session/report ids, figure counts, must-not hits, and from the review the goal-met verdict and mean score - what `index.html` renders |

### Status vocabulary

| Status | Meaning |
|---|---|
| `complete` | The interview reached its terminal sentinel: the sim said DONE (a study: after results were presented, or at `--until bundle` once a bundle was submitted) |
| `stalled` | Study: the oracle attempt cap was exceeded, or a post-oracle gate never resolved |
| `budget` | The consultant+sim token cap (`TESTBENCH_TOKEN_CAP`) was exceeded |
| `max-turns` | The kind's turn cap (`TESTBENCH_MAX_TURNS` for a study) was reached with no terminal sentinel seen |
| `infra` | An unexpected error - a turn errored twice, a timeout, an upload that failed, or any other exception; see `error` |

### Porting notes

Ported from zygon's `evals/interviews/run.py` (the loop, closure assignment, outcome
shape) and `user_sim.py` (persona template, closure blocks). What changed:

- **The oracle is the runs pipeline**, not a shelled `bin/harness oracle` subprocess - the
  settle event that resumes the chat after a `submit_bundle` dispatch carries the `run-ref`
  part naming the run (the dispatching turn itself carries none), and the run's terminal
  status and verdict are read back over the API instead of parsed from a JSON blob on disk.
- **No gate or nudge loop.** zygon's driver ran the report/tracker contract checkers itself
  and fed FAIL lines back into the conversation as nudges; this harness measures only - it
  calls the same `artifacts/check` endpoint but records the verdict in `checks`, never
  coaches the consultant with it.
- **The sim opens the conversation.** zygon's consultant backend owned the first turn (a
  slash command's opening prompt); here the sim sends the first message, since the app has
  no such backend-owned opener.
- **`DONE` replaces `SESSION COMPLETE`.** The sim's own sentinel for "I have what I need",
  since there is no consultant-side sentinel parser to match against.
- **The verdict comes from the resume message**, not a driver-parsed `ORACLE RESULT:` line -
  the app's `event`-role message text is matched against `Bundle verdict: <verdict>`
  directly, since the driver never shells the oracle itself.

Not ported at all: `backends.py` CLI transports, `SESSION ABANDONED` (no consultant
sentinel exists to abandon), cost caps and the `OraclePane` TTY (nothing here shells a
metered subprocess), and `user_data` candidates (no chat-file hand-off exists).

## Frontend

A Vite + React + TypeScript console, in `frontend/`, that builds to `testbench/static/` and is
served by `testbench serve` (the app's static mount picks it up once `index.html` exists there).
Ported conventions and dependency majors from pypsa-app's own frontend - React 19, Vite 8,
Tailwind 4, `@base-ui/react`, TanStack Query 5, react-router 8, openapi-fetch, oxlint - but a
separate `npm` project, no dependency on pypsa-app's frontend package.

```bash
cd frontend
npm install                 # or `npm ci` from the committed lockfile
npm run dev                 # dev server at :5173, proxying /api and /v1 to the console at :4318
npm run build                # tsc -b && vitest run && vite build, output to ../testbench/static
npm run lint                  # oxlint --deny-warnings
npm run test                  # vitest only
```

Run `testbench serve` (or `testbench up`) pointed at the built `testbench/static/` to see the console at
its own root.

### Console walkthrough

- **Sessions** (`/`) - the merged session list (`GET /api/sessions`), with a batch filter and a
  "New session" dialog. The dialog picks a project and model, then an opener: type text
  directly, or pick a packaged persona whose `opener` line seeds the conversation.
- **Session** (`/sessions/{id}`) - the header (live chip, model, batch), the turn timeline down
  the left rail, and a tab strip: **Trace** (the turn's span tree and one span's full detail -
  system instructions, tool definitions, messages), **Prompt** (the reconstructed first model
  request, diffable against another turn's), **Chat** (the conversation as the app's own
  frontend would render it), **Artifacts** (specs/bundle content plus the three
  referee stage verdicts), and **Runs & figures** (anything a turn kicked off). The live chip
  goes green once the session's SSE span stream (`GET /api/sessions/{id}/live`) is open, and the
  timeline/trace tab re-fetch without a refresh as spans arrive.
- **Composer** - pinned under the tab strip: a textarea plus "Send as user" posts free text to
  `POST /api/sessions/{id}/compose`; "Let the sim answer" (beside a persona picker) posts to
  `POST /api/sessions/{id}/sim-reply`, which drafts the next user line from the conversation so
  far and sends it the same way. Both are SSE responses the composer reads by hand (`readSse` in
  `lib/sse.ts` - `EventSource` can't POST): the composer disables for the stream's duration, a
  sim reply's drafted text appears in the (disabled) textarea while its turn streams, and the
  turn/messages/artifacts/runs/figures queries are invalidated once the stream ends.

**The opener flow**: "New session" never sends the opener to `POST /api/sessions` - it rides
along as router state on the navigation to `/sessions/{id}` (`{ kind: "text", text }` or
`{ kind: "persona", key }`). The session page hands that state to the composer, which
auto-sends it exactly once on mount (typed text composes, a persona hands off to the sim) and
then clears the router state, so refreshing the session page never resends it.

A sim hand-off (both the composer's "Let the sim answer" and a persona opener) needs
`TESTBENCH_SIM_API_KEY` set on the console process; without it, `sim-reply` answers 409 naming the
variable.

### Regenerating the API types

`frontend/src/lib/api/schema.d.ts` is generated from testbench's OpenAPI schema and committed.
Regenerate it after any route or schema change in `testbench/api.py` / `testbench/schemas.py`:

```bash
uv run python scripts/dump_openapi.py   # writes repo-root openapi.json

# openapi-typescript needs the classic TypeScript compiler API, which the
# published typescript@7 (frontend's own pin, the native compiler) does not
# have - run it with an isolated toolchain instead of frontend's own
# node_modules, from any directory:
npx -y -p typescript@5.9 -p openapi-typescript@7 \
  openapi-typescript openapi.json -o frontend/src/lib/api/schema.d.ts
```

Commit both `openapi.json` and the regenerated `schema.d.ts` together.
