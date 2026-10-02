"""The phase's acceptance test, one walk of the whole interview loop.

Policy query, artifacts, pre-bundle check, bundle submit, run settle, resume,
results, post-oracle check. Drives the tool impls directly, the way the model
would call them turn by turn, over the in-process HTTP API (ASGI transport).
No LLM anywhere. Reuses the run harness established in test_agent_bundle.py:
app_factory, the autouse eager-flow seam, a fake pixi shim, and a registered
project's local git repo.

The fake pixi shim writes the fixture network to the run's PREPARED target
only, never the solved one. wind.yaml's L1 boundary carries a solved-stage
assert that always raises (a bogus DataFrame column, see
test_referee_network_asserts.py), so a bundle citing that recipe can only
settle "pass" when the picked network is the prepared one.
"""

import os
import subprocess
import time
import uuid
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi import FastAPI
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.orm import Session

from agent.artifact_tools import read_artifact_impl, write_artifact_impl
from agent.bundle_tools import submit_bundle_impl
from agent.check_tools import check_artifacts_impl
from agent.deps import TurnDeps
from agent.policy_tools import get_policy_coverage_impl, query_policy_impl
from agent.schemas import KnowledgeConfig, ProjectDirInfo
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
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
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.projects.workdir import create_session_dir
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.utils.agent_token import mint_turn_token
from tests.helpers.report import fill_todo as _fill_todo
from tests.helpers.report import filled_bullets as _filled_bullets
from tests.helpers.report import plot_directive as _plot_directive

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
FIXTURE_NETWORK = Path(__file__).parent / "fixtures" / "networks" / "eur_mini.nc"
# The pypsa-eur profile's composed target for the workdir's run.name "test"
# and horizon 2050. The solved half matches RENDERED_TARGET in
# test_agent_bundle.py.
PREPARED_PATH = "resources/test/networks/composed_2050.nc"
COAL_RECORD_ID = "DE-coal-phaseout-2038-kvbg"

BUNDLE_TEXT = yaml.safe_dump(
    {
        "schema_version": "1",
        "problem": "cheapest way to decarbonize heat in DE by 2040",
        "model": "pypsa-eur",
        "version_anchor": {"ref": "abc123", "date": "2026-01-01"},
        "iterations": [
            {
                "id": 1,
                "trigger": {"kind": "initial"},
                "changes": [
                    {
                        "kind": "config",
                        "payload": {
                            "key": "renewable.onwind.capacity_per_sqkm",
                            "value": 4.0,
                        },
                        "justified_by": {
                            "book": "generation_conversion",
                            "recipe": "wind",
                            "rung": "L1",
                        },
                    }
                ],
                "extraction": [],
                "run": None,
            }
        ],
    },
    sort_keys=False,
)

GOOD_SPECS = """
schema_version: "1"
keys:
  question:
    value: "What is the cheapest way to decarbonize heat in DE by 2040?"
    why: "the user's framing, kept verbatim"
  model:
    value: pypsa-eur
    why: "geography is Germany, in scope for eur"
  countries:
    value: [DE]
    why: "the user narrowed the study to Germany"
  topic_card:
    value: heat-decarbonisation
    why: "the one topic card the study runs on"
  sectors:
    value: all
    why: "the model's default coupling, kept"
  carriers:
    value: [air-source-heat-pump]
    why: "the technology the question hinges on"
  foresight:
    value: overnight
    why: "single-year is the default, no pathway cited"
  planning_horizons:
    value: [2040]
    why: "single target year, matches overnight foresight"
  spatial_resolution:
    value: 5
    why: "five nodes keep the solve laptop-sized"
  temporal_resolution:
    value: 168h
    why: "weekly averaging, the question is not about time"
  emissions_target:
    value: null
    why: "the user wants an uncapped run"
  extraction:
    value: "system cost"
    why: "the number that answers the question"
  scenarios:
    value: null
    why: "one case: the question asks for a level, not a comparison"
  policy:
    value: "the 2040 heat decarbonisation target, no subsidy in scope"
    why: "the user named the target; subsidies are out of scope"
"""


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        knowledge_root=KNOWLEDGE_ROOT,
        run_runtime="unsafe-process",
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
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True
    )
    return repo


_PIXI_SHIM = f"""#!/bin/bash
if [ "$2" = "python" ]; then
  exit 0
fi
mkdir -p "$(dirname "{PREPARED_PATH}")"
cp "{FIXTURE_NETWORK}" "{PREPARED_PATH}"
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
    app.state.backend_registry.register(backend)
    return backend


def _mint_turn_with_registered_project(
    db: Session, user: User, repo: Path
) -> tuple[str, Project, AgentSession]:
    project = Project(name="p", path=str(repo))
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.flush()
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return mint_turn_token(user.id, turn.id), project, session


def _wait_for_terminal(run_id: uuid.UUID, timeout: float = 20.0) -> Run:
    """Poll the run row until the eager flow's thread settles it, or fail."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with new_session() as db:
            row = db.get(Run, run_id)
            if row is not None and row.status in TERMINAL_STATUSES:
                return row
        time.sleep(0.05)
    msg = f"run {run_id} never reached a terminal status"
    raise AssertionError(msg)


@pytest.mark.prefect
async def test_interview_loop_walks_policy_to_post_oracle(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    pixi: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # evaluate_monitors/outcome_text never call turns.start themselves, but a
    # delivery that did would otherwise try to reach a real model. Stubbed
    # defensively.
    monkeypatch.setattr(app.state.turns, "start", lambda spec: None)

    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    token, project, session = _mint_turn_with_registered_project(db, user, repo)
    _add_backend(app, db)
    create_session_dir(project, session.id)

    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://app:8000"
    ) as http:
        deps = TurnDeps(
            app_base_url="http://app:8000",
            turn_token=token,
            http=http,
            project=ProjectDirInfo(
                project_id=str(project.id), workflow_url=None, workdir=str(repo)
            ),
            knowledge=KnowledgeConfig(root=str(KNOWLEDGE_ROOT)),
        )

        # 1. policy coverage, then one DE regulation query for the coal row.
        coverage = await get_policy_coverage_impl(deps, "DE")
        assert coverage["coverage"]["regulation"] != "missing"

        queried = await query_policy_impl(
            deps, "DE", "regulation", year=None, technology="coal", scenario=None
        )
        coal_row = next(r for r in queried["rows"] if r["record_id"] == COAL_RECORD_ID)
        assert coal_row["source_url"]

        # 2. report.md and specs.yaml, filled to pre-bundle content.
        report_text = (await read_artifact_impl(deps, "report.md"))["content"]
        report_text = _fill_todo(
            report_text, "problem-statement", _filled_bullets(3, "problem")
        )
        report_text = _fill_todo(
            report_text, "modelling-ansatz", _filled_bullets(4, "ansatz")
        )
        policy_block = (
            f"<!-- refs: regulation.csv {COAL_RECORD_ID} -->\n"
            f"- Coal generation exits by 2038 under "
            f"[{coal_row['source']}]({coal_row['source_url']})\n"
            "- No subsidy programme is recorded for coal in this slice\n"
            "- The exit date, not a carbon price, is the binding constraint"
        )
        report_text = _fill_todo(report_text, "policy-context", policy_block)
        for slot_id, name in (
            ("assumptions", "1-assumptions"),
            ("fleet", "2-fleet"),
            ("grid", "3-grid"),
            ("demand", "4-demand"),
        ):
            report_text = _fill_todo(report_text, slot_id, _plot_directive(name))
        write_result = await write_artifact_impl(deps, "report.md", report_text)
        assert not any(
            f["level"] == "fail" for f in write_result["verdict"]["findings"]
        )

        tracker_write = await write_artifact_impl(deps, "specs.yaml", GOOD_SPECS)
        assert not any(
            f["level"] == "fail" for f in tracker_write["verdict"]["findings"]
        )

        # 3. pre-bundle passes.
        pre_bundle = await check_artifacts_impl(deps, "pre-bundle")
        assert pre_bundle["passed"] is True, pre_bundle["fix"]

        # 4. a config-only bundle citing the fixture wind recipe at L1.
        bundle_write = await write_artifact_impl(deps, "bundle.yaml", BUNDLE_TEXT)
        assert not any(
            f["level"] == "fail" for f in bundle_write["verdict"]["findings"]
        )
        submitted = await submit_bundle_impl(deps)
        assert "error" not in submitted, submitted
        run_id = uuid.UUID(submitted["run_id"])

        # 5. the eager flow runs the fake pixi shim, which drops the fixture
        # network at the run's prepared target.
        settled = _wait_for_terminal(run_id)
        assert settled.status is RunStatus.COMPLETED

        # 6. arming and evaluating a monitor for the run settles the bundle
        # and reports the verdict through its outcome text.
        monitor = monitors_module.arm_monitor(
            db,
            session=session,
            kind=MonitorKind.RUN,
            subject_id=run_id,
            name=str(run_id),
            message="watching the bundle run",
        )
        await monitors_module.evaluate_monitors()
        db.refresh(monitor)
        text = monitors_module.outcome_text(db, monitor)
        assert "Bundle verdict: pass" in text

        # negative branch: Results has no content yet, so post-oracle fails
        # on the missing result figure. The tracker's absent "runs" key is
        # not required at any stage, so the tracker check still passes.
        pre_results = await check_artifacts_impl(deps, "post-oracle")
        assert pre_results["passed"] is False
        report_fails = [
            f["code"] for f in pre_results["report"]["findings"] if f["level"] == "fail"
        ]
        assert "figures-results" in report_fails
        tracker_fails = [
            f["code"]
            for f in pre_results["tracker"]["findings"]
            if f["level"] == "fail"
        ]
        assert tracker_fails == []

        # 7. Results: lead bullets, the four results figures, and a closing
        # policy-read paragraph.
        report_text = report_text.replace(
            "## Results\n",
            "## Results\n"
            "- The solved network still clears coal past the 2038 exit\n"
            "- Capacity shifts toward cheaper firm alternatives once it exits\n",
        )
        for slot_id, name in (
            ("result", "5-result"),
            ("capacity-map", "6-capacity-map"),
            ("energy-flows", "7-energy-flows"),
            ("dispatch-weeks", "8-dispatch-weeks"),
        ):
            report_text = _fill_todo(report_text, slot_id, _plot_directive(name))
        policy_read = (
            f"<!-- refs: regulation.csv {COAL_RECORD_ID} -->\n"
            "- The run still clears coal capacity past the agreed 2038 exit\n"
            "- Directional only, this bundle iteration is not a compliance check\n"
            f"- Cost, not carbon price, drives this solve "
            f"[{coal_row['source']}]({coal_row['source_url']})"
        )
        report_text = _fill_todo(report_text, "policy-read", policy_read)
        await write_artifact_impl(deps, "report.md", report_text)

        post_oracle = await check_artifacts_impl(deps, "post-oracle")
        assert post_oracle["passed"] is True, post_oracle["fix"]
