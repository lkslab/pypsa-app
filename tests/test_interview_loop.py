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
test_referee_network_asserts.py), so a bundle citing that carrier card can only
settle "pass" when the picked network is the prepared one.
"""

import os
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
from agent.findings_tools import add_finding_impl
from agent.policy_tools import prefetch_policy
from agent.schemas import KnowledgeConfig, ProjectDirInfo
from agent.workdir import get_run_status_impl
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    BackendType,
    ComputeBackendRow,
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    RunStatus,
    User,
)
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent.findings import FindingsBlock, render_block
from pypsa_app.backend.services.figure_bundles import (
    FigureMeta,
    create_bundle,
)
from pypsa_app.backend.services.projects.workdir import (
    create_session_dir,
    read_report_file,
)
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.utils.agent_token import mint_turn_token
from tests.test_agent_bundle import (
    FIXTURE_NETWORK,
    GOOD_SPECS,
    KNOWLEDGE_ROOT,
    _bundle_doc,
    _local_git_repo,
)
from tests.test_figure_bundles import VALID_FIGURE_JSON

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
# The profile's prepared target for the study's single scenario: run.name
# "study", planning horizon 2040 from the specs. The solved half matches
# RENDERED_TARGET in test_agent_bundle.py.
PREPARED_PATH = "resources/study/networks/composed_2040.nc"
COAL_RECORD_ID = "DE-coal-phaseout-2038-kvbg"


def _bundle_text() -> str:
    doc = _bundle_doc()
    lever = doc["iterations"][0]["changes"][-1]
    # The pre-rename key: a stored bundle must still submit.
    lever["justified_by"]["recipe"] = lever["justified_by"].pop("card")
    return yaml.safe_dump(doc, sort_keys=False)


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


def _figure(project: Project, session_id: uuid.UUID, anchor: str) -> str:
    """Store one app-drawn chart as a scriptless project figure bundle, the
    way an analyst's draw lands, and hand back its id."""
    return create_bundle(
        project,
        figure_json=VALID_FIGURE_JSON,
        script="",
        meta=FigureMeta(
            title=anchor, networks="custom", session_id=session_id, anchor=anchor
        ),
    )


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

        # 1. the one registry read a policy dispatch makes, for the coal row.
        prefetch = await prefetch_policy(deps, ["DE"], ["coal"])
        assert prefetch.coverage["DE"]["regulation"] != "missing"
        coal_row = next(
            r
            for r in prefetch.tables["regulation"].rows
            if r["record_id"] == COAL_RECORD_ID
        )
        assert coal_row["source_url"]

        # 2. specs.yaml, filled to pre-bundle content. Findings stays empty
        # until a chart exists: nothing is written before the run.
        assert await read_artifact_impl(deps, "specs.yaml")
        specs_write = await write_artifact_impl(deps, "specs.yaml", GOOD_SPECS)
        assert not any(f["level"] == "fail" for f in specs_write["verdict"]["findings"])

        # 3. pre-bundle passes.
        pre_bundle = await check_artifacts_impl(deps, "pre-bundle")
        assert pre_bundle["passed"] is True, pre_bundle["fix"]

        # 4. a config-only bundle: the frame cited to the specs plus one
        # lever citing the fixture wind carrier card at L1. The write's
        # verdict already carries the frame check.
        bundle_write = await write_artifact_impl(deps, "bundle.yaml", _bundle_text())
        bundle_findings = bundle_write["verdict"]["findings"]
        assert not any(f["level"] == "fail" for f in bundle_findings)
        assert any(f["code"] == "frame-ok" for f in bundle_findings)
        submitted = await submit_bundle_impl(deps)
        assert "error" not in submitted, submitted
        assert submitted["submission"] == 1
        assert submitted["run_names"] == ["study"]
        assert submitted["shared_resources"]["policy"] == "base"
        run_id = uuid.UUID(submitted["run_id"])

        # 5. the eager flow runs the fake pixi shim, which drops the fixture
        # network at the run's prepared target.
        settled = _wait_for_terminal(run_id)
        assert settled.status is RunStatus.COMPLETED

        # 6. the run monitor's fired text settles the bundle and reports the
        # verdict with every scenario's own.
        with new_session() as fresh:
            settled_run = fresh.get(Run, run_id)
            assert settled_run is not None
            resume_text = monitors_module._run_fired_text(fresh, settled_run)
        assert "Bundle verdict: pass (submission 1)" in resume_text
        assert f"Scenarios: study pass ({PREPARED_PATH})" in resume_text

        # The run status the analyst reads names every scenario's network.
        status = await get_run_status_impl(deps, str(run_id))
        assert status["submission"] == 1
        assert [(s["name"], s["network_path"]) for s in status["scenarios"]] == [
            ("study", PREPARED_PATH)
        ]
        assert status["verdict"] == "pass"

        # The specs' absent "runs" key is not required at any stage, so the
        # post-oracle check passes on the specs alone; Findings is no gate.
        post_oracle = await check_artifacts_impl(deps, "post-oracle")
        assert post_oracle["passed"] is True, post_oracle["fix"]
        assert "report" not in post_oracle

        # 7. Findings: the results charts the analyst drew, filed one block
        # each; the first creates the session's report row.
        blocks = []
        for anchor in ("result", "capacity-map", "energy-flows", "dispatch-weeks"):
            figure_id = _figure(project, session.id, f"fig-{anchor}")
            filed = await add_finding_impl(
                deps,
                figure_id,
                f"{anchor} headline",
                gist=f"{anchor} gist",
            )
            assert filed["action"] == "added"
            assert filed["name"] == "Findings"
            blocks.append(
                FindingsBlock(
                    figure_id=figure_id,
                    headline=f"{anchor} headline",
                    gist=f"{anchor} gist",
                )
            )
        with new_session() as fresh:
            stored = fresh.get(AgentSession, session.id)
            assert stored is not None
            assert stored.report_id is not None
            assert stored.report.name == "Findings"
            text = read_report_file(stored.project, stored.report_id)
        assert text == "\n\n".join(render_block(b) for b in blocks) + "\n"
