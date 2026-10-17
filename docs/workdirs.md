# Project workdirs

A project's workdir *is* the workflow git checkout: repo content at the root, so a rule's
`results/output.txt` lists as `results/output.txt` with no prefix. `backend/kernel/workdir.py` is
the only module allowed to touch workdir paths. The app hands runner and the agent the resolved
absolute path (`workdir_path`, `ProjectDirInfo.workdir`); neither derives a project directory from
an id.

## Provisioned and registered

Provisioned projects live under `{projects_root}/{project_id}`. Registered projects (local mode,
`Project.path` set) use the user's own directory in place.

The app is a guest in a registered directory. Runs execute the working tree as-is on any backend
the user may use, with HEAD recorded per run, and git state is never mutated. The app's only writes
are:

- `.pypsa-app/` content;
- the `*.record/` directory it converts next to a network file (and, for an upload, the record in
  the project's `networks/` folder, plus the uploaded or opened source kept beside it as
  `networks/<stem><suffix>`: a hardlink of the app's staged file or a copy of a user's, deliberately
  not git-excluded since it is the project's input and its per-upload name would only accumulate
  exclude lines);
- the idempotent `.pypsa-app/` and `*.record/` lines in `.git/info/exclude`;
- after a run on a remote backend, the files that run produced, pulled newer-local-wins and never
  deleting anything local.

Delete only unregisters. Identity lives in `.pypsa-app/project.json`, so a moved directory
reattaches to the same project row on re-registration; a checkout without one at a path the app
already knows was deleted and cloned again, and nothing survives that (the stale project and its
contents are deleted before the new one is created).

## App-owned state

App-owned state lives in a git-excluded `.pypsa-app/` inside the workdir (`project.json`, the run
control files runner writes, and project-owned figure bundles under `figures/<id>/` — a script's
output, or an app-drawn chart with an empty `generate.py` and `regenerable: false` — each holding
`figure.json`, `generate.py` and `meta.json`). For a provisioned project the `.pypsa-app/`
container is created eagerly at project creation, and the session dir at session creation, so the
assistant's artifacts (`specs.yaml`, and the Findings report row) work before any workflow clone.
The workflow checkout is cloned lazily (`clone_workflow`, an init+fetch into the pre-existing
container), and only runs and config writes gate on it via `has_workflow`, never artifact or
figure ops.

Listings and file resolution hide every dot-prefixed segment, so `.pypsa-app/`, `.git/` and
`.snakemake/` never surface through the API.

## Charts

Main's inline chart definitions coexist with figure bundles on dev: a chart is an inline
definition (source, form, networks, query) the app renders live from the networks' records, no
stored chart row; a figure is a project-owned bundle under `.pypsa-app/figures/<id>/`. A
session's own figures, opaque uploads a tool call drops into chat, live under its own session
dir instead, distinct from a project-owned bundle.
