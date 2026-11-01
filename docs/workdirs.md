# Project workdirs

A project's workdir *is* the workflow git checkout: repo content at the root, so a rule's
`results/output.txt` lists as `results/output.txt` with no prefix. `backend/workdir/` is
the one package that names the project root, the containment guard and the app's layout;
other modules do I/O on the paths it returns and read the checkout's own files under a
root they were handed. The runner and the exec host build control dirs under their own
`APP_DIR` contract, and two containment guards exist by design (the app's in
`workdir.tree`, the runner's). The app hands runner and the agent the resolved absolute
path (`workdir_path`, `ProjectDirInfo.workdir`); neither derives a project directory from an id.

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

Delete removes the rows and the `.pypsa-app/` dir inside a registered directory, nothing else.
Identity lives in `.pypsa-app/project.json`, so a moved directory reattaches to the same project
row on re-registration.

## App-owned state

App-owned state lives in a git-excluded `.pypsa-app/` inside the workdir (`project.json`, the run
control files runner writes). Only `backend/workdir/` names its layout; the database holds every
fact the app coordinates on, and the workdir holds only what another party reads as a
file. For a provisioned project the `.pypsa-app/` container is created eagerly at
project creation, and the session dir at session creation. The session dir holds
`runs/<run_id>/config.yaml` only, the one session file snakemake reads; the study lives in
rows (`Study`, `StudyRun`), as does the session's Findings report, so the study tools work
before any workflow clone. The workflow checkout is cloned lazily (`clone_workflow`, an
init+fetch into the pre-existing container), and only runs and config writes gate on it via
`has_workflow`, never study ops.

Listings and file resolution hide every dot-prefixed segment, so `.pypsa-app/`, `.git/` and
`.snakemake/` never surface through the API.

## Charts

Charts are not files and not rows: a chart is an inline definition (source, form, networks,
query) the app renders live from the networks' records, so no stored chart and no
`figures/<id>/` bundle exists.
