# Scenarios

A scenario is a project frozen at a state worth returning to: a fresh project on the tile
hero, a network just imported, a study interview with `specs.yaml` filled, a playground
session after its first answer, a long exchange with Bob and its figures. Start the dev
server into one and the browser opens on that state, pristine on every start:

```bash
uv run pypsa-app --scenario bob-figures            # one scenario, browser opens on it
uv run pypsa-app --scenario all --no-browser       # every scenario, one project each
uv run pypsa-app --scenario all --provision        # also clone each scenario's workflow
python -m pypsa_app.scenarios list                 # what is here
```

Without `--data-dir` the server uses a fresh, timestamped data dir under the user's cache
directory (printed at start), so your own data dir is never written to. With `--data-dir`,
scenarios are restored into it, replacing an earlier restore of the same scenario. The
frozen part is the state *before* the step under test; the next turn runs live against
the current code with the recorded history.

## Recording one

Drive a running local-mode instance to the state you want (the browser, the API, or a
mix), then record its project while the server keeps running:

```bash
DATA_DIR=~/pypsa-app-scratch python -m pypsa_app.scenarios record "Scenario: Bob with figures" bob-figures \
    --title "Bob with figures" --description "eur_mini imported, two charts drawn, no report yet" \
    --open "/projects/{project}"
```

The first argument is the project's id or unique name, the second the scenario name; the
recording lands under this directory (or `--dest`). `--title` names the restored project
`Scenario: <title>` and `--description` becomes its description. A scenario can be built by
restoring another one into a scratch data dir (`--data-dir`) and driving it on: row ids
another scenario already holds are written as new ones, so the two still serve side by side. `--open` is the path the browser opens
after a restore; `{project}`, `{session}` (the newest), `{report}` (the newest) and
`{network}` (the first) resolve to the restored ids. The chat pane opens the project's
newest session by itself, so `/projects/{project}` is enough for a chat state and
`/projects/{project}/reports/{report}` or `/networks/{network}` opens an editor tab
beside it.

## What travels, and what does not

```
scenario.yaml    title, description, open, provenance (the recorded data dir and app version)
rows.json        the project's rows: project, networks, reports, sessions with messages and monitors
app_dir/         the project's .pypsa-app/ tree: reports, figure bundles, session dirs
networks/<id>/   the datarecord of each uploaded network
```

Rows travel as data and are inserted through the ORM after this build's migrations, never
as a database file, so a bumped Alembic revision cannot strand a scenario. A column the
build no longer has fails the restore naming it; re-record or edit `rows.json`. Ids and
timestamps are kept verbatim (files are keyed by them); the restoring instance's own user
becomes the owner; the recorded data dir's path is rewritten in the stored chat parts and
model history.

A hand-written `verify.yaml` beside the recording says what to check from the state and
what the next step should do, for the verify skill; it is never recorded, and `--force`
keeps it.

Left out on purpose: runs and their jobs (scenarios are runless), armed monitors, the LLM
key, the Prefect state, and the workflow checkout (its url and recorded HEAD are kept; `--provision`
clones it). A registered project (`pypsa-app ~/my-study`) cannot be recorded, only a
provisioned one.

Keep committed scenarios small: `tests/fixtures/networks/eur_mini.nc` (236 KB) is the
network to import, not `scripts/seed-networks/*`. The recorder warns above 20 MB. Private
ones go under `scenarios/local/`, which is gitignored.
