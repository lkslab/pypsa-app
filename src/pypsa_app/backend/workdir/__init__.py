"""The one package that names the project root, the containment guard and the layout.

Callers may use a path it returned but never join into the layout or restate its
names, which `tests/structure/test_layering.py` enforces. The agent layer may not
import it (#297). `workdir.git` is the one module that shells out to git.

The app hands the runner and the agent the resolved absolute path (`workdir_path` on
the runner's spec, `ProjectDirInfo.workdir` on the agent's side), and neither derives
a project directory from an id. The runner and the exec host build control dirs under
their own `APP_DIR` contract, so two containment guards exist by design, the app's in
`workdir.tree` and the runner's.

Model-authored file writes take `services/projects/workdir.write_workdir_file` under
the editor gate, `resolve_visible` and the refusal while a run is live in the
workdir. A command's inputs travel as the call's `stdin` and do not touch the
checkout. Calls never write through a separate funnel. Under `microvm` the VM mount
table is the write policy, so a path it refuses is a path the VM cannot write. Under
`unsafe-process` a live run in the workdir makes every call refuse. The app-side
writers (reports, the study row, study closing) are services the agent calls with
the turn's `Access`, and each opens with a role check.

A git-excluded `.pypsa-app/` inside the workdir holds `.pypsa-app/project.json` and
`sessions/<sid>/runs/<run_id>/config.yaml`, the one session file snakemake reads.
Only this package names its layout. The database holds every fact the app
coordinates on, and the workdir holds only what another party reads as a file. For a
provisioned project the `.pypsa-app/` container is created eagerly at project
creation, and the session dir at session creation. The workflow checkout is cloned
lazily (`clone_workflow`, an init+fetch into the pre-existing container), and only
runs and config writes gate on it via `has_workflow`, never study ops. The study
lives in rows (`Study`, `StudyRun`), as does the session's Findings report, so the
study tools work before any workflow clone. Listings and file resolution hide every
dot-prefixed segment.
"""
