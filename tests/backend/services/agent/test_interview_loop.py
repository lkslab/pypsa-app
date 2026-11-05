"""The phase's acceptance test, one walk of the whole interview loop.

Policy query, specs, pre-bundle check, bundle write and submit, run settle,
resume, results, post-oracle check. Drives the tool impls directly, the way the
model would call them turn by turn, over the services they call
(`agent.calls`). No LLM anywhere.

The fake pixi shim writes the fixture network to both of the run's verify
targets, so settlement finds every declared network present.
"""

import asyncio
import os
import subprocess
import uuid
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.agent import policy_tools, study_tools
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentSession,
    BackendType,
    ComputeBackendRow,
    MonitorKind,
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    RunStatus,
    User,
)
from pypsa_app.backend.schemas.study import Bundle
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent.outcomes import outcome_text
from pypsa_app.backend.services.agent.session_log import MemorySessionLog
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.workdir.paths import create_session_dir
from tests.helpers.agent import (
    capture_opened_turns,
    deps_for,
    evaluate_monitors,
    run_context,
)
from tests.helpers.jobs import drain_jobs
from tests.helpers.knowledge import FIXTURE_TREE, fixture_knowledge, fixture_policy
from tests.helpers.study import GOOD_SPECS, bundle_doc

FIXTURE_NETWORK = Path(__file__).parents[3] / "fixtures" / "networks" / "eur_mini.nc"
# The pypsa-eur profile's composed target for the workdir's run.name "test"
# and horizon 2050. The solved half matches RENDERED_TARGET in
# test_agent_bundle.py.
PREPARED_PATH = "resources/test/networks/composed_2050.nc"
SOLVED_PATH = "results/test/networks/solved_2050.nc"
COAL_RECORD_ID = "DE-coal-phaseout-2038-kvbg"

BUNDLE = Bundle.model_validate(bundle_doc())


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        mode="server",
        knowledge_dir=str(FIXTURE_TREE),
        exec_runtime="unsafe-process",
    )


def _local_git_repo(tmp_path: Path) -> Path:
    """A registered project's workdir, a real git checkout the run executes in place."""
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "t@example.invalid"],
        ["git", "config", "user.name", "t"],
    ):
        subprocess.run(args, cwd=repo, check=True, capture_output=True)
    (repo / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    (repo / "config").mkdir()
    (repo / "config" / "config.default.yaml").write_text(
        yaml.safe_dump(
            {
                "run": {"name": "test"},
                "planning_horizons": [2050],
                "scenario": {"opts": [""]},
                "renewable": {"onwind": {"capacity_per_sqkm": 3.0}},
            }
        )
    )
    (repo / "scripts").mkdir()
    (repo / "scripts" / "build_renewable_profiles.py").write_text(
        "cap = cfg['renewable']['onwind']['capacity_per_sqkm']\n"
    )
    (repo / "pixi.lock").write_text("version: 6\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True
    )
    return repo


_PIXI_SHIM = f"""#!/bin/bash
if [ "$1" = "install" ]; then
  exit 0
fi
case " $* " in
  *" python -c "*) exit 0 ;;
esac
for target in "{PREPARED_PATH}" "{SOLVED_PATH}"; do
  mkdir -p "$(dirname "$target")"
  cp "{FIXTURE_NETWORK}" "$target"
done
echo "snakemake starting"
echo "snakemake done"
exit 0
"""


@pytest.fixture
def pixi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    shim = bindir / "pixi"
    shim.write_text(_PIXI_SHIM)
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")


def _add_backend(app: FastAPI, db: Session) -> ComputeBackendRow:
    backend = ComputeBackendRow(name="local", type=BackendType.LOCAL, is_active=True)
    db.add(backend)
    db.commit()
    return backend


def _registered_project(
    db: Session, user: User, repo: Path
) -> tuple[Project, AgentSession]:
    project = Project(name="p", path=str(repo))
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return project, session


async def _wait_for_terminal(run_id: uuid.UUID) -> Run:
    """Execute the queued run job and its settle job off the loop, then read the row."""
    await asyncio.to_thread(drain_jobs, kinds=("run", "settle"))
    with new_session() as db:
        row = db.get(Run, run_id)
    assert row is not None
    assert row.status in TERMINAL_STATUSES, f"run {run_id} never settled"
    return row


async def test_interview_loop_walks_policy_to_post_oracle(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    pixi: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # evaluate_monitors/outcome_text never start a turn themselves, but a
    # delivery that did would otherwise try to reach a real agent. Stubbed
    # defensively.
    capture_opened_turns(monkeypatch)

    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project, session = _registered_project(db, user, repo)
    _add_backend(app, db)
    create_session_dir(project, session.id)

    deps = deps_for(
        db,
        user=user,
        project_row=project,
        session=session,
        project=ProjectDirInfo(
            project_id=str(project.id), workflow_url=None, workdir=str(repo)
        ),
        knowledge=fixture_knowledge(),
        policy=fixture_policy(),
    )

    # 1. policy coverage, then one DE regulation query for the coal row.
    coverage = await policy_tools.get_policy_coverage(run_context(deps), "DE")
    assert coverage["coverage"]["regulation"] != "missing"

    queried = await policy_tools.query_policy(
        run_context(deps),
        "DE",
        "regulation",
        year=None,
        technology="coal",
        scenario=None,
    )
    coal_row = next(r for r in queried["rows"] if r["record_id"] == COAL_RECORD_ID)
    assert coal_row["source_url"]

    for key, entry in GOOD_SPECS.items():
        settled = await study_tools.settle_spec(
            run_context(deps), key, entry["value"], entry["why"]
        )
        assert "error" not in settled, settled
        fails = [f for f in settled["verdict"]["findings"] if f["level"] == "fail"]
        assert fails == [], settled

    pre_bundle = await study_tools.check_study(run_context(deps))
    assert pre_bundle["stage"] == "pre-bundle"
    assert pre_bundle["passed"] is True, pre_bundle["fix"]

    bundle_write = await study_tools.write_bundle(run_context(deps), BUNDLE)
    assert not any(f["level"] == "fail" for f in bundle_write["findings"])
    submitted = await study_tools.submit_bundle(run_context(deps))
    assert "error" not in submitted, submitted
    run_id = uuid.UUID(submitted["run_id"])

    # The fake pixi shim drops the fixture network at the run's prepared target.
    settled = await _wait_for_terminal(run_id)
    assert settled.status is RunStatus.COMPLETED

    # The settle job wrote the verdict, so a monitor armed on the run reports it.
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run_id,
        name=str(run_id),
        message="watching the bundle run",
    )
    await evaluate_monitors(MemorySessionLog())
    db.refresh(monitor)
    text = outcome_text(db, monitor)
    assert "Bundle verdict: pass" in text

    post_run = await study_tools.check_study(run_context(deps))
    assert post_run["stage"] == "post-oracle"
    assert post_run["specs"]["findings"], "the specs verdict is reported"
    assert [f for f in post_run["specs"]["findings"] if f["level"] == "fail"] == []
