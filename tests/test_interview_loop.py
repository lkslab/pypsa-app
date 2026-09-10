"""The phase's acceptance test, one walk of the whole interview loop.

Policy query, artifacts, pre-bundle check, bundle submit, run settle, resume,
results, post-oracle check. Drives the tool impls directly, the way the model
would call them turn by turn, over the in-process HTTP API (ASGI transport).
No LLM anywhere. Reuses the run harness established in test_agent_baseline.py
and test_agent_bundle.py: app_factory, the autouse eager-flow seam, a fake
pixi shim, and a registered project's local git repo.

The fake pixi shim writes the fixture network to the run's PREPARED target
only, never the solved one. wind.yaml's L1 boundary carries a solved-stage
assert that always raises (a bogus DataFrame column, see
test_referee_network_asserts.py), so a bundle citing that carrier card can only
settle "pass" when the picked network is the prepared one.
"""

import json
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

from agent import knowledge_tools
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
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    Visibility,
)
from pypsa_app.backend.services.agent import resume as resume_module
from pypsa_app.backend.services.backend_registry import LOCAL_BACKEND_URL
from pypsa_app.backend.services.project_workdir import ensure_session_dir
from pypsa_app.backend.services.run_status import TERMINAL_STATUSES
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.utils.agent_token import mint_turn_token

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
FIXTURE_NETWORK = (
    Path(__file__).parent
    / "fixtures"
    / "plots"
    / "results"
    / "baseline"
    / "networks"
    / "eur_mini.nc"
)
# The default variant's rendered targets, run.name "baseline" per the
# fixture's config.yaml, clusters 5, opts empty, sector_opts 168H, horizon
# 2050. The solved half matches RENDERED_TARGET in test_agent_bundle.py.
PREPARED_PATH = "resources/baseline/networks/base_s_5__168H_2050.nc"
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
                            # The pre-rename key: a stored bundle must still submit.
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

GOOD_TRACKER = """
schema_version: "1"
keys:
  question:
    value: "What is the cheapest way to decarbonize heat in DE by 2040?"
    why: "the user's framing, kept verbatim"
  model:
    value: pypsa-eur
    why: "geography is Germany, in scope for eur"
  country:
    value: DE
    why: "study country confirmed by the user"
  topic_card:
    value: heat-decarbonisation
    why: "the one topic card the study runs on"
  foresight:
    value: overnight
    why: "single-year is the default, no pathway cited"
  planning_horizons:
    value: [2040]
    why: "single target year, matches overnight foresight"
  resolution_variant:
    value: default
    why: "no named variant agreed, baseline resolution"
  emissions_target:
    value: null
    why: "no target agreed yet, explicit absence"
  extraction:
    value: "system cost"
    why: "the number that answers the question"
"""


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        knowledge_dir=str(KNOWLEDGE_ROOT),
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


def _add_backend(db: Session) -> SnakedispatchBackend:
    backend = SnakedispatchBackend(name="local", url=LOCAL_BACKEND_URL, is_active=True)
    db.add(backend)
    db.commit()
    return backend


def _mint_turn_with_registered_project(
    db: Session, user: User, repo: Path
) -> tuple[str, Project, AgentSession]:
    project = Project(
        user_id=user.id, name="p", visibility=Visibility.PRIVATE, path=str(repo)
    )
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


def _filled_bullets(anchor: str, n: int, prefix: str) -> str:
    bullets = "\n".join(f"- {prefix} agreement {i}" for i in range(n))
    return f"{anchor}\n{bullets}\n"


def _figure(
    sdir: Path,
    name: str,
    plot_id: str,
    params: dict | None = None,
    *,
    source: object | None = None,
) -> str:
    """Fabricate one rendered figure triple, the plot tool's contract shape,
    without actually rendering anything."""
    fig_dir = sdir / "figures" / name
    fig_dir.mkdir(parents=True)
    meta: dict[str, object] = {"plot_id": plot_id, "params": params or {}}
    if source is not None:
        meta["source"] = source
    (fig_dir / "meta.json").write_text(json.dumps(meta))
    (fig_dir / "figure.png").write_bytes(b"")
    (fig_dir / "figure.html").write_bytes(b"")
    return f"figures/{name}/figure.png"


@pytest.mark.prefect
async def test_interview_loop_walks_policy_to_post_oracle(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    pixi: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(knowledge_tools, "_ready", {str(KNOWLEDGE_ROOT)})
    # _prepare_resume never calls turns.start itself, but a resume that did
    # would otherwise try to reach a real model. Stubbed defensively.
    monkeypatch.setattr(app.state.turns, "start", lambda **_kw: None)

    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    token, project, session = _mint_turn_with_registered_project(db, user, repo)
    _add_backend(db)
    sdir = ensure_session_dir(project, session.id)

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

        # 2. report.md and tracker.yaml, filled to pre-bundle content.
        report_text = await read_artifact_impl(deps, "report.md")
        report_text = report_text.replace(
            "# <what the study is about>",
            "# Coal phase-out cost impact for DE by 2040",
        )
        report_text = report_text.replace(
            "<!-- z:problem-statement -->\n",
            _filled_bullets("<!-- z:problem-statement -->", 3, "problem"),
        )
        report_text = report_text.replace(
            "<!-- z:modelling-ansatz -->\n",
            _filled_bullets("<!-- z:modelling-ansatz -->", 4, "ansatz"),
        )
        policy_block = (
            "<!-- z:policy-context -->\n"
            f"<!-- refs: regulation.csv {COAL_RECORD_ID} -->\n"
            f"- Coal generation exits by 2038 under "
            f"[{coal_row['source']}]({coal_row['source_url']})\n"
            "- No subsidy programme is recorded for coal in this slice\n"
            "- The exit date, not a carbon price, is the binding constraint\n"
        )
        report_text = report_text.replace("<!-- z:policy-context -->\n", policy_block)
        for name, plot_id, params, anchor in (
            ("1-assumptions", "assumptions", {}, "<!-- z:fig-assumptions -->"),
            ("2-fleet", "network_map", {"layer": "fleet"}, "<!-- z:fig-fleet -->"),
            ("3-grid", "network_map", {"layer": "grid"}, "<!-- z:fig-grid -->"),
            ("4-demand", "demand_validation", {}, "<!-- z:fig-demand -->"),
        ):
            src = _figure(sdir, name, plot_id, params)
            report_text = report_text.replace(
                f"{anchor}\n", f"{anchor}\n![fig]({src})\n*validation figure*\n"
            )
        write_result = await write_artifact_impl(deps, "report.md", report_text)
        assert not any(
            f["level"] == "fail" for f in write_result["verdict"]["findings"]
        )

        tracker_write = await write_artifact_impl(deps, "tracker.yaml", GOOD_TRACKER)
        assert not any(
            f["level"] == "fail" for f in tracker_write["verdict"]["findings"]
        )

        # 3. pre-bundle passes.
        pre_bundle = await check_artifacts_impl(deps, "pre-bundle")
        assert pre_bundle["passed"] is True, pre_bundle["fix"]

        # 4. a config-only bundle citing the fixture wind carrier card at L1.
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

        # 6. _prepare_resume settles the bundle and reports the verdict.
        resume_payload = resume_module._prepare_resume(
            run_id, app.state.backend_registry
        )
        assert resume_payload is not None
        assert "Bundle verdict: pass" in resume_payload["prompt"]

        # negative branch: Results has no content yet, so post-oracle fails
        # on the missing result figure. The tracker's absent "runs" key is
        # not required at any stage, so the tracker check still passes.
        pre_results = await check_artifacts_impl(deps, "post-oracle")
        assert pre_results["passed"] is False
        report_fails = [
            f["code"] for f in pre_results["report"]["findings"] if f["level"] == "fail"
        ]
        assert "figure-result" in report_fails
        tracker_fails = [
            f["code"]
            for f in pre_results["tracker"]["findings"]
            if f["level"] == "fail"
        ]
        assert tracker_fails == []

        # 7. Results: lead bullets, the four results figures (the run's own
        # cited by run id), and a closing policy-read paragraph.
        report_text = report_text.replace(
            "## Results\n",
            "## Results\n"
            "- The solved network still clears coal past the 2038 exit\n"
            "- Capacity shifts toward cheaper firm alternatives once it exits\n",
        )
        run_id_str = str(run_id)
        result_src = _figure(
            sdir, "5-result", "compare_runs", source={"run_id": run_id_str}
        )
        report_text = report_text.replace(
            "<!-- z:fig-result -->\n",
            f"<!-- z:fig-result -->\n![result]({result_src})\n*result figure*\n",
        )
        capacity_src = _figure(
            sdir,
            "6-capacity-map",
            "network_map",
            {"layer": "fleet", "optimised": True},
            source={"run_id": run_id_str},
        )
        report_text = report_text.replace(
            "<!-- z:fig-capacity-map -->\n",
            f"<!-- z:fig-capacity-map -->\n![capacity]({capacity_src})\n"
            "*capacity map*\n",
        )
        flows_src = _figure(sdir, "7-energy-flows", "energy_flows", {})
        report_text = report_text.replace(
            "<!-- z:fig-energy-flows -->\n",
            f"<!-- z:fig-energy-flows -->\n![flows]({flows_src})\n*energy flows*\n",
        )
        dispatch_src = _figure(
            sdir,
            "8-dispatch-weeks",
            "dispatch_weeks",
            {},
            source={"run_id": run_id_str},
        )
        report_text = report_text.replace(
            "<!-- z:fig-dispatch-weeks -->\n",
            f"<!-- z:fig-dispatch-weeks -->\n![dispatch]({dispatch_src})\n"
            "*dispatch weeks*\n",
        )
        policy_read = (
            "<!-- z:results-policy-read -->\n"
            f"<!-- refs: regulation.csv {COAL_RECORD_ID} -->\n"
            "- The run still clears coal capacity past the agreed 2038 exit\n"
            "- Directional only, this bundle iteration is not a compliance check\n"
            f"- Cost, not carbon price, drives this solve "
            f"[{coal_row['source']}]({coal_row['source_url']})\n"
        )
        report_text = report_text.replace(
            "<!-- z:results-policy-read -->\n", policy_read
        )
        await write_artifact_impl(deps, "report.md", report_text)

        post_oracle = await check_artifacts_impl(deps, "post-oracle")
        assert post_oracle["passed"] is True, post_oracle["fix"]
