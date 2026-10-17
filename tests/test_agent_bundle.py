"""submit_bundle: turning a verified bundle into a dispatched app run.

`gate_bundle`/`build_run_spec` are exercised as pure functions over a
registered project's workdir carrying fixture artifacts. The route is
exercised through the back-channel with a minted turn token, the
`_eager_flow_runs` seam and a fake `pixi` shim so a local dispatch actually
completes.
"""

import asyncio
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.auth.credentials import mint_scoped_credential
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.record import convert_to_record
from pypsa_app.backend.kernel.workdir import (
    bundle_run_dir,
    bundle_run_reldir,
    create_session_dir,
    project_dir,
    record_dest,
)
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    BackendType,
    ComputeBackendRow,
    MonitorKind,
    MonitorState,
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    RunJob,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent.bundle import (
    BundleError,
    build_run_spec,
    bundle_run_index_from_configfile,
    gate_bundle,
    read_manifest,
    settle_bundle_run,
    submit_bundle,
)
from pypsa_app.backend.services.agent.resume import start_resume_turn
from pypsa_app.backend.settings import API_V1_PREFIX, settings
from tests.helpers.agent import capture_turn_specs

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
FIXTURE_NETWORK = Path(__file__).parent / "fixtures" / "networks" / "eur_mini.nc"
MODEL = "pypsa-eur"
# What the pypsa-eur profile renders to for the fixture workdir's config.
COMPOSED_TARGET = "resources/test/networks/composed_2050.nc"
RENDERED_TARGET = "results/test/networks/solved_2050.nc"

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


def _bundle_doc(
    *,
    invocation: dict | None = None,
    extra_changes: list[dict] | None = None,
    extraction: list[dict] | None = None,
) -> dict:
    doc: dict = {
        "schema_version": "1",
        "problem": "test bundle",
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
                            "card": "wind",
                            "rung": "L1",
                        },
                    },
                    *(extra_changes or []),
                ],
                "extraction": extraction or [],
                "run": None,
            }
        ],
    }
    if invocation is not None:
        doc["invocation"] = invocation
    return doc


def _bundle_text(**kwargs: object) -> str:
    return yaml.safe_dump(_bundle_doc(**kwargs), sort_keys=False)


# --- session artifact fixtures ------------------------------------------------


def _write_passing_session(
    db: Session,
    project: Project,
    session: AgentSession,
    bundle_text: str | None = None,
) -> None:
    """specs.yaml/bundle.yaml as session-dir files. No report row: the gate
    reads specs and bundle alone."""
    sdir = create_session_dir(project, session.id)
    (sdir / "specs.yaml").write_text(GOOD_SPECS)
    if bundle_text is not None:
        (sdir / "bundle.yaml").write_text(bundle_text)


# --- workdir fixtures ---------------------------------------------------------


def _local_git_repo(tmp_path: Path) -> Path:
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
                "scenario": {"opts": [""], "clusters": [5]},
                "solving": {"solver": {"name": "gurobi", "options": "gurobi"}},
                "renewable": {"onwind": {"capacity_per_sqkm": 3.0}},
            }
        )
    )
    (repo / "scripts").mkdir()
    (repo / "scripts" / "build_renewable_profiles.py").write_text(
        "cap = cfg['renewable']['onwind']['capacity_per_sqkm']\n"
        "solver = cfg['solving']['solver']['name']\n"
    )
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True
    )
    return repo


_PIXI_SHIM = """#!/bin/bash
if [ "$2" = "python" ]; then
  exit 0
fi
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


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        knowledge_root=KNOWLEDGE_ROOT,
    )


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def add_user(
    db: Session,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=status)
    db.add(user)
    db.commit()
    return user


def _add_backend(
    db: Session, name: str = "local", *, local: bool = True
) -> ComputeBackendRow:
    type_ = BackendType.LOCAL if local else BackendType.SLURM_SSH
    backend = ComputeBackendRow(name=name, type=type_, is_active=True)
    db.add(backend)
    db.commit()
    return backend


EUR_URL = "https://github.com/lkslab/pypsa-eur"
FIXTURE_URL = "http://gitserver/workflow.git"


def _registered_project(
    db: Session, user: User, repo: Path, workflow_url: str = EUR_URL
) -> Project:
    project = Project(name="p", path=str(repo), workflow_url=workflow_url)
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def _mint_turn(db: Session, user: User, project: Project) -> tuple[str, AgentSession]:
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.flush()
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return mint_scoped_credential(user.id, project.id, turn.id, kind="turn"), session


# --- gate_bundle / build_run_spec (pure functions) ---------------------------


def test_gate_bundle_passes(app: FastAPI, db: Session, tmp_path: Path) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session, _bundle_text())

    bundle = gate_bundle(session)

    assert bundle.problem == "test bundle"


def test_gate_bundle_passes_for_a_session_with_no_report(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    _write_passing_session(db, project, session, _bundle_text())

    gate_bundle(session)

    db.refresh(session)
    assert session.report_id is None


def test_gate_bundle_missing_bundle_yaml_raises_artifact_error(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    from pypsa_app.backend.services.agent.artifacts import ArtifactError

    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session)

    with pytest.raises(ArtifactError):
        gate_bundle(session)


def test_gate_bundle_code_change_fails_kind_not_executable(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    extra_changes = [
        {
            "kind": "code",
            "payload": {"file": "scripts/x.py", "content": "x = 1"},
            "justified_by": {
                "book": "generation_conversion",
                "card": "wind",
                "rung": "L2",
            },
        }
    ]
    _write_passing_session(
        db, project, session, _bundle_text(extra_changes=extra_changes)
    )

    with pytest.raises(BundleError, match="kind-not-executable"):
        gate_bundle(session)


def test_gate_bundle_extraction_while_exec_inactive_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    (repo / "extract.py").write_text("import argparse\n")
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    extraction = [
        {
            "script": "extract.py",
            "outputs": [],
            "justified_by": {"book": "extraction", "metric": "capacity"},
        }
    ]
    _write_passing_session(db, project, session, _bundle_text(extraction=extraction))

    with pytest.raises(BundleError, match="extraction-disabled"):
        gate_bundle(session)


def test_gate_bundle_missing_extraction_script_fails(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Patched on the class since patching the instance field would permanently
    # mark it in __pydantic_fields_set__ and leak into later tests.
    monkeypatch.setattr(type(settings), "agent_exec_active", property(lambda _: True))
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    extraction = [
        {
            "script": "missing.py",
            "outputs": [],
            "justified_by": {"book": "extraction", "metric": "capacity"},
        }
    ]
    _write_passing_session(db, project, session, _bundle_text(extraction=extraction))

    with pytest.raises(BundleError, match="script-missing"):
        gate_bundle(session)


def test_gate_bundle_failing_specs_gate_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    _write_passing_session(db, project, session, _bundle_text())
    specs_text = GOOD_SPECS.replace(
        "  foresight:\n"
        "    value: overnight\n"
        '    why: "single-year is the default, no pathway cited"\n',
        "",
    )
    (sdir / "specs.yaml").write_text(specs_text)

    with pytest.raises(BundleError, match="key-missing"):
        gate_bundle(session)


def _specs_citing_bundle(card: str = "emissions_target") -> str:
    doc = _bundle_doc()
    doc["iterations"][0]["changes"][0]["justified_by"] = {
        "book": "specs",
        "card": card,
        "rung": "L0",
    }
    return yaml.safe_dump(doc, sort_keys=False)


def test_gate_bundle_refuses_a_specs_citation_of_an_unsettled_key(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    _write_passing_session(db, project, session, _specs_citing_bundle("assumptions"))

    with pytest.raises(BundleError, match="specs-key-unsettled"):
        gate_bundle(session)


def test_gate_bundle_accepts_a_specs_citation_of_a_settled_key(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    _write_passing_session(db, project, session, _specs_citing_bundle())
    sdir = create_session_dir(project, session.id)
    (sdir / "specs.yaml").write_text(
        GOOD_SPECS.replace(
            '    value: null\n    why: "the user wants an uncapped run"',
            '    value: {2040: 0.5}\n    why: "half of 1990"',
        )
    )

    gate_bundle(session)


def test_build_run_spec_folds_config_over_the_profile_and_renders_targets(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session, _bundle_text())

    spec = build_run_spec(session)

    overlay = yaml.safe_load(spec.config_text)
    assert overlay["renewable"]["onwind"]["capacity_per_sqkm"] == 4.0
    assert overlay["solving"]["solver"]["name"] == "highs"
    assert spec.targets == [COMPOSED_TARGET, RENDERED_TARGET]
    assert spec.verify == [("prepared", COMPOSED_TARGET), ("solved", RENDERED_TARGET)]


def test_build_run_spec_config_change_wins_over_the_base_solver(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    change = {
        "kind": "config",
        "payload": {"key": "solving.solver.name", "value": "cbc"},
        "justified_by": {
            "book": "generation_conversion",
            "card": "wind",
            "rung": "L1",
        },
    }
    _write_passing_session(db, project, session, _bundle_text(extra_changes=[change]))

    spec = build_run_spec(session)

    overlay = yaml.safe_load(spec.config_text)
    assert overlay["solving"]["solver"]["name"] == "cbc"
    assert overlay["solving"]["solver"]["options"] == "highs-default"
    assert overlay["renewable"]["onwind"]["capacity_per_sqkm"] == 4.0


def _unprofiled_bundle_text(*, invocation: dict | None = None) -> str:
    doc = _bundle_doc(invocation=invocation)
    doc["model"] = "workflow"
    doc["iterations"][0]["changes"][0]["justified_by"] = {
        "book": "specs",
        "card": "emissions_target",
        "rung": "L0",
    }
    return yaml.safe_dump(doc, sort_keys=False)


def _unprofiled_session(
    db: Session, tmp_path: Path, *, invocation: dict | None = None
) -> tuple[Project, AgentSession]:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo, workflow_url=FIXTURE_URL)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(
        db, project, session, _unprofiled_bundle_text(invocation=invocation)
    )
    return project, session


def test_build_run_spec_unprofiled_project_has_no_targets_or_verify(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _project, session = _unprofiled_session(db, tmp_path)

    spec = build_run_spec(session)

    assert spec.model == "workflow"
    assert spec.targets == []
    assert spec.verify == []
    assert yaml.safe_load(spec.config_text) == {
        "renewable": {"onwind": {"capacity_per_sqkm": 4.0}}
    }


def test_build_run_spec_unprofiled_project_renders_invocation_entries(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    invocation = {
        "extra_targets": ["results/extra_{scenario.clusters}.nc"],
        "verify_networks": [
            {"stage": "solved", "path": "results/n_{scenario.clusters}.nc"}
        ],
    }
    _project, session = _unprofiled_session(db, tmp_path, invocation=invocation)

    spec = build_run_spec(session)

    assert spec.targets == ["results/extra_5.nc"]
    assert spec.verify == [("solved", "results/n_5.nc")]


def test_gate_bundle_model_differing_from_the_workflow_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo, workflow_url=FIXTURE_URL)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session, _bundle_text())

    with pytest.raises(BundleError) as exc:
        gate_bundle(session)

    assert "model-mismatch" in exc.value.detail
    assert "bundle model 'pypsa-eur' but the project's workflow is 'workflow'" in (
        exc.value.detail
    )


def test_gate_bundle_extraction_with_no_verify_network_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    repo = _local_git_repo(tmp_path)
    (repo / "extract.py").write_text("import argparse\n")
    user = db.scalar(select(User).where(User.username == "system"))
    project = _registered_project(db, user, repo, workflow_url=FIXTURE_URL)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    doc = yaml.safe_load(_unprofiled_bundle_text())
    doc["iterations"][0]["extraction"] = [
        {
            "script": "extract.py",
            "outputs": [],
            "justified_by": {"book": "extraction", "metric": "capacity"},
        }
    ]
    _write_passing_session(db, project, session, yaml.safe_dump(doc, sort_keys=False))

    with pytest.raises(BundleError, match="verify-missing"):
        gate_bundle(session)


def test_gate_bundle_network_asserts_with_no_verify_network_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(
        db,
        project,
        session,
        _bundle_text(invocation={"replace_verify_networks": []}),
    )

    with pytest.raises(BundleError, match="verify-missing"):
        gate_bundle(session)


def test_gate_bundle_collected_only_verify_network_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(
        db,
        project,
        session,
        _bundle_text(
            invocation={
                "replace_verify_networks": [
                    {"stage": "collected", "path": "results/collected.nc"}
                ]
            }
        ),
    )

    with pytest.raises(BundleError, match="verify-missing"):
        gate_bundle(session)


def test_gate_bundle_nothing_network_dependent_passes_with_no_verify_network(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _project, session = _unprofiled_session(db, tmp_path)

    assert gate_bundle(session).model == "workflow"


def test_settle_bundle_run_unprofiled_run_passes_with_no_network_declared(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo, workflow_url=FIXTURE_URL)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_unprofiled_bundle_text())
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(project, session.id, 1, run, verify=[])

    text = settle_bundle_run(db, run)

    assert "Bundle verdict: pass" in text
    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "pass"
    assert {
        "level": "skip",
        "code": "no-network-declared",
        "msg": "no verify network declared -- post-run network checks skipped",
    } in manifest["findings"]


def test_build_run_spec_renders_invocation_extra_targets(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    invocation = {"extra_targets": ["results/extra_{scenario.clusters}.nc"]}
    _write_passing_session(db, project, session, _bundle_text(invocation=invocation))

    spec = build_run_spec(session)

    assert "results/extra_5.nc" in spec.targets


# --- submit_bundle / route ----------------------------------------------------


@pytest.mark.prefect
async def test_submit_bundle_dispatches_a_run(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session, _bundle_text())
    backend = _add_backend(db)

    run, index = await submit_bundle(
        db, user=user, session=session, project=project, backend=backend
    )

    assert index == 1
    assert run.kind == "bundle"
    assert run.agent_session_id == session.id
    assert run.configfile == f".pypsa-app/sessions/{session.id}/runs/1/config.yaml"
    assert RENDERED_TARGET in (run.snakemake_args or [])

    on_disk = (project_dir(project) / run.configfile).read_text()
    cfg = yaml.safe_load(on_disk)
    assert cfg["renewable"]["onwind"]["capacity_per_sqkm"] == 4.0

    manifest = read_manifest(project, session.id, index)
    assert manifest["run_id"] == str(run.id)
    assert manifest["verify"]
    assert {"stage": "solved", "path": RENDERED_TARGET} in manifest["verify"]
    assert "variant" not in manifest

    second_run, second_index = await submit_bundle(
        db, user=user, session=session, project=project, backend=backend
    )
    assert second_index == 2
    assert second_run.id != run.id


@pytest.mark.prefect
async def test_submit_bundle_pull_is_the_files_pull_plus_anchored_verify_paths(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    (repo / "pypsa-app.yaml").write_text("pull: [logs/**]\nkeep: [/resources/]\n")
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session, _bundle_text())
    backend = _add_backend(db)

    run, index = await submit_bundle(
        db, user=user, session=session, project=project, backend=backend
    )

    verify = [e["path"] for e in read_manifest(project, session.id, index)["verify"]]
    assert RENDERED_TARGET in verify
    assert run.pull == ["logs/**", *(f"/{p}" for p in verify)]
    assert run.keep == ["/resources/"]


@pytest.mark.prefect
async def test_submit_bundle_without_a_layout_file_pulls_everything(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session, _bundle_text())
    backend = _add_backend(db)

    run, _ = await submit_bundle(
        db, user=user, session=session, project=project, backend=backend
    )

    assert run.pull is None
    assert run.keep == []


async def test_submit_bundle_on_hpc_backend_raises(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    backend = _add_backend(db, name="remote", local=False)

    with pytest.raises(BundleError, match="local backend"):
        await submit_bundle(
            db, user=user, session=session, project=project, backend=backend
        )


@pytest.mark.prefect
def test_route_submits_and_returns_manifest_path(
    client: TestClient, db: Session, tmp_path: Path, pixi: None
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    token, session = _mint_turn(db, user, project)
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session, _bundle_text())
    _add_backend(db)

    r = client.post(
        f"{AGENT_PREFIX}/bundle/submit",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 201, r.text
    body = r.json()
    assert body["name"] == "bundle-o1"
    assert body["model"] == MODEL
    assert body["manifest_path"] == "runs/1/manifest.json"
    assert RENDERED_TARGET in body["targets"]
    assert body["ref"] == f':run{{id="{body["run_id"]}"}}'
    monitor_id = uuid.UUID(body["monitor_id"])
    with new_session() as fresh:
        monitor = fresh.get(AgentMonitor, monitor_id)
        assert monitor is not None
        assert monitor.session_id == session.id
        assert monitor.subject_id == uuid.UUID(body["run_id"])
        assert monitor.kind == MonitorKind.RUN
        assert monitor.name == "bundle-o1"
        assert monitor.state == MonitorState.ARMED


def test_route_no_bundle_yet_is_422(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    token, session = _mint_turn(db, user, project)
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session)
    _add_backend(db)

    r = client.post(
        f"{AGENT_PREFIX}/bundle/submit",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422, r.text


def test_route_on_hpc_backend_is_422_with_local_only_message(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    token, session = _mint_turn(db, user, project)
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session, _bundle_text())
    _add_backend(db, name="remote", local=False)

    r = client.post(
        f"{AGENT_PREFIX}/bundle/submit",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422, r.text
    assert "local backend" in r.json()["detail"]


@pytest.mark.prefect
def test_route_beside_a_cluster_lands_on_local(
    client: TestClient, db: Session, tmp_path: Path, pixi: None
) -> None:
    """An empty body with the local sentinel beside a cluster picks local."""
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    token, session = _mint_turn(db, user, project)
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session, _bundle_text())
    local = _add_backend(db)
    _add_backend(db, name="zecm", local=False)

    r = client.post(
        f"{AGENT_PREFIX}/bundle/submit",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 201, r.text
    assert db.get(Run, uuid.UUID(r.json()["run_id"])).backend_id == local.id


def test_route_naming_a_cluster_is_the_local_only_refusal(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    token, session = _mint_turn(db, user, project)
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session, _bundle_text())
    _add_backend(db)
    _add_backend(db, name="zecm", local=False)

    r = client.post(
        f"{AGENT_PREFIX}/bundle/submit",
        json={"backend": "zecm"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422, r.text
    assert "local backend" in r.json()["detail"]


# --- settle_bundle_run --------------------------------------------------------

EXTRACTION_PASS_SCRIPT = """\
import argparse
import csv
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--network", required=True)
parser.add_argument("--outdir", required=True)
args = parser.parse_args()

outdir = Path(args.outdir)
outdir.mkdir(parents=True, exist_ok=True)
with (outdir / "result.csv").open("w", newline="") as fh:
    writer = csv.writer(fh)
    writer.writerow(["carrier", "capacity"])
    writer.writerow(["onwind", "4.0"])
"""


def _bundle_run(
    db: Session,
    *,
    user: User,
    project: Project | None,
    session_id: uuid.UUID,
    index: int = 1,
    status: RunStatus = RunStatus.COMPLETED,
) -> Run:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id if project is not None else None,
        agent_session_id=session_id,
        workflow="dummy",
        configfile=f"{bundle_run_reldir(session_id, index)}/config.yaml",
        kind="bundle",
        status=status,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def _write_manifest(
    project: Project,
    session_id: uuid.UUID,
    index: int,
    run: Run,
    *,
    verify: list[dict],
) -> None:
    manifest = {
        "version": 1,
        "run_id": str(run.id),
        "index": index,
        "model": MODEL,
        "bundle_sha256": "test",
        "configfile": run.configfile,
        "targets": [],
        "verify": verify,
        "created": "2026-01-01T00:00:00+00:00",
    }
    path = bundle_run_dir(project, session_id, index) / "manifest.json"
    path.write_text(json.dumps(manifest))


def _place_network(project: Project, relpath: str, *, convert: bool = True) -> None:
    """Copy the fixture network into the workdir and, unless `convert` is off,
    convert it to the current record the referee reads."""
    dest = project_dir(project) / relpath
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURE_NETWORK, dest)
    if convert:
        convert_to_record(
            dest,
            record_dest(project, relpath),
            staging_root=project_dir(project) / ".pypsa-app" / "staging",
            origin="converted",
            source_path=relpath,
            run_id=None,
            display_name=dest.name,
            replace=True,
        )


def test_settle_bundle_run_pass_updates_manifest_and_resume_prompt(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Verifying at the prepared stage gives a clean pass, since the solved
    # stage for this variant also carries a failing and a raising assert.
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/prepared.nc")
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "prepared", "path": "results/networks/prepared.nc"}],
    )

    text = settle_bundle_run(db, run)

    assert "Bundle verdict: pass" in text
    assert "Manifest: runs/1/manifest.json (session artifact)" in text

    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "pass"
    codes = [f["code"] for f in manifest["findings"]]
    assert "assert-pass" in codes
    assert "settled_at" in manifest

    monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.configfile or run.workflow,
        message="watching the bundle run",
    )

    calls = capture_turn_specs(monkeypatch)

    asyncio.run(monitors_module.evaluate_monitors())
    deliveries = monitors_module.claim_deliveries()
    assert len(deliveries) == 1
    asyncio.run(start_resume_turn(deliveries[0], app.state.turn_log))

    db.refresh(session)
    prompt_text = session.messages[0].parts["parts"][0]["text"]
    assert "Bundle verdict: pass" in prompt_text
    assert "Manifest: runs/1/manifest.json (session artifact)" in prompt_text
    assert len(calls) == 1


def test_settle_bundle_run_failing_assert_settles_fail(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/solved.nc")
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "solved", "path": "results/networks/solved.nc"}],
    )

    text = settle_bundle_run(db, run)

    assert "Bundle verdict: fail" in text
    assert "offshore DC wind generators should appear" in text

    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "fail"
    codes = [f["code"] for f in manifest["findings"]]
    assert "assert-failed" in codes
    assert "assert-error" in codes


def test_settle_bundle_run_missing_solved_falls_back_to_prepared(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/prepared.nc")
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[
            {"stage": "solved", "path": "results/networks/solved.nc"},
            {"stage": "prepared", "path": "results/networks/prepared.nc"},
        ],
    )

    settle_bundle_run(db, run)

    manifest = read_manifest(project, session.id, 1)
    findings = manifest["findings"]
    assert any(
        f["level"] == "warn"
        and f["code"] == "artifact-missing"
        and f["msg"] == "results/networks/solved.nc"
        for f in findings
    )
    assert any(f["code"] == "assert-pass" for f in findings)
    assert manifest["verdict"] == "pass"


def test_settle_bundle_run_unconverted_network_fails_network_missing(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/prepared.nc", convert=False)
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "prepared", "path": "results/networks/prepared.nc"}],
    )

    settle_bundle_run(db, run)

    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "fail"
    assert any(
        f["code"] == "network-missing"
        and f["msg"] == "the network has no current record"
        for f in manifest["findings"]
    )


def test_settle_bundle_run_stale_record_fails_network_missing(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/prepared.nc")
    source = project_dir(project) / "results/networks/prepared.nc"
    stat = source.stat()
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "prepared", "path": "results/networks/prepared.nc"}],
    )

    settle_bundle_run(db, run)

    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "fail"
    assert any(f["code"] == "network-missing" for f in manifest["findings"])


def test_settle_bundle_run_no_network_at_all_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "solved", "path": "results/networks/solved.nc"}],
    )

    text = settle_bundle_run(db, run)

    assert "Bundle verdict: fail" in text
    assert "no-network" in text

    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "fail"
    assert any(f["code"] == "no-network" for f in manifest["findings"])


def test_settle_bundle_run_failed_status_settles_fail_and_writes_manifest(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    run = _bundle_run(
        db, user=user, project=project, session_id=session.id, status=RunStatus.FAILED
    )
    _write_manifest(project, session.id, 1, run, verify=[])

    text = settle_bundle_run(db, run)

    assert text == (
        "Bundle verdict: fail\nManifest: runs/1/manifest.json (session artifact)"
    )
    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "fail"
    assert manifest["findings"] == []
    assert "settled_at" in manifest


def test_settle_bundle_run_crashed_status_settles_infra_error_and_writes_manifest(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    run = _bundle_run(
        db, user=user, project=project, session_id=session.id, status=RunStatus.CRASHED
    )
    _write_manifest(project, session.id, 1, run, verify=[])

    text = settle_bundle_run(db, run)

    assert text == (
        "Bundle verdict: infra-error\nManifest: runs/1/manifest.json (session artifact)"
    )
    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "infra-error"
    assert manifest["findings"] == []
    assert "settled_at" in manifest


def test_settle_bundle_run_missing_manifest_settles_infra_error(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """No manifest.json was ever written for this index, so read_manifest raises."""
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    run = _bundle_run(db, user=user, project=project, session_id=session.id)

    text = settle_bundle_run(db, run)

    assert "Bundle verdict: infra-error" in text
    assert "runs/1/manifest.json" in text
    assert str(project_dir(project)) not in text


def test_settle_bundle_run_corrupt_manifest_settles_infra_error(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """Invalid bytes on disk raise UnicodeDecodeError or JSONDecodeError, which
    settlement must catch and return instead of raising."""
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    bundle_run_dir(project, session.id, 1).joinpath("manifest.json").write_bytes(
        b"\xff\xfe not valid json or utf-8"
    )

    text = settle_bundle_run(db, run)

    assert "Bundle verdict: infra-error" in text
    assert "runs/1/manifest.json" in text


def test_settle_bundle_run_project_gone_settles_infra_error(
    app: FastAPI, db: Session
) -> None:
    """A run whose project id no longer resolves, since SQLite does not
    enforce SET NULL on deletion."""
    session_id = uuid.uuid4()
    run = Run(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        agent_session_id=session_id,
        workflow="dummy",
        configfile=f"{bundle_run_reldir(session_id, 1)}/config.yaml",
        kind="bundle",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()

    text = settle_bundle_run(db, run)

    assert "Bundle verdict: infra-error" in text
    assert "runs/1/manifest.json" in text


def test_settle_bundle_run_collected_only_verify_path_does_not_fail_no_network(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    collected = project_dir(project) / "results" / "summary.csv"
    collected.parent.mkdir(parents=True, exist_ok=True)
    collected.write_text("carrier,capacity\n")
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "collected", "path": "results/summary.csv"}],
    )

    text = settle_bundle_run(db, run)

    assert "no-network" not in text
    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "pass"
    assert not any(f["code"] == "no-network" for f in manifest["findings"])


def test_settle_bundle_run_extraction_runs_and_validates_outputs(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type(settings), "agent_exec_active", property(lambda _: True))
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    (repo / "extract.py").write_text(EXTRACTION_PASS_SCRIPT)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    extraction = [
        {
            "script": "extract.py",
            "outputs": [
                {"path": "result.csv", "contract": "columns: carrier, capacity"}
            ],
            "justified_by": {"book": "extraction", "metric": "capacity"},
        }
    ]
    (sdir / "bundle.yaml").write_text(_bundle_text(extraction=extraction))
    _place_network(project, "results/networks/prepared.nc")
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "prepared", "path": "results/networks/prepared.nc"}],
    )

    settle_bundle_run(db, run)

    outdir = bundle_run_dir(project, session.id, 1) / "extraction"
    assert (outdir / "result.csv").is_file()

    manifest = read_manifest(project, session.id, 1)
    codes = [f["code"] for f in manifest["findings"]]
    assert "script-ran" in codes
    assert "output" in codes


# Fixed, not uuid4(): xdist workers must collect identical test ids.
_SESSION_ID = "4c19e684-951b-46d0-8832-9393ce8ccf59"


@pytest.mark.parametrize(
    ("configfile", "expected"),
    [
        (f".pypsa-app/sessions/{_SESSION_ID}/runs/7/config.yaml", 7),
        (f".pypsa-app/sessions/{_SESSION_ID}/runs/1/config.yaml", 1),
        ("config/test/config.validator.yaml", None),
        (f".pypsa-app/sessions/{_SESSION_ID}/runs/abc/config.yaml", None),
        (f".pypsa-app/sessions/{_SESSION_ID}/runs/7/config.yml", None),
        (f"other/sessions/{_SESSION_ID}/runs/7/config.yaml", None),
    ],
)
def test_bundle_run_index_from_configfile(
    configfile: str, expected: int | None
) -> None:
    assert bundle_run_index_from_configfile(configfile) == expected


def _failed_run_with_job(
    db: Session,
    tmp_path: Path,
    cause_class: RunJobCauseClass | None,
    cause: str | None = None,
) -> tuple[Run, Project, AgentSession]:
    user = db.scalar(select(User).where(User.username == "system"))
    project = _registered_project(db, user, _local_git_repo(tmp_path))
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    run = _bundle_run(
        db, user=user, project=project, session_id=session.id, status=RunStatus.FAILED
    )
    if cause_class is not None:
        db.add(
            RunJob(
                run_id=run.id,
                snakemake_job_id=1,
                rule="solve",
                status=RunJobStatus.FAILED,
                cause_class=cause_class,
                cause=cause,
            )
        )
        db.commit()
        db.refresh(run)
    _write_manifest(project, session.id, 1, run, verify=[])
    return run, project, session


@pytest.mark.parametrize(
    ("cause_class", "verdict"),
    [
        (RunJobCauseClass.EXTERNAL_TRANSIENT, "transient"),
        (RunJobCauseClass.SCHEDULER_INFRA, "infra-error"),
    ],
)
def test_settle_bundle_run_failed_job_cause_sets_verdict_and_cause_line(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    cause_class: RunJobCauseClass,
    verdict: str,
) -> None:
    run, project, session = _failed_run_with_job(
        db, tmp_path, cause_class, "HTTP 503 from the data server"
    )

    text = settle_bundle_run(db, run)

    assert text == (
        f"Bundle verdict: {verdict}\nCause: HTTP 503 from the data server\n"
        "Manifest: runs/1/manifest.json (session artifact)"
    )
    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == verdict
    (finding,) = manifest["findings"]
    assert finding["code"] == cause_class.value
    assert finding["level"] == "warn"
    assert "HTTP 503 from the data server" in finding["msg"]


def test_settle_bundle_run_transient_without_a_cause_text_still_names_one(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    run, project, session = _failed_run_with_job(
        db, tmp_path, RunJobCauseClass.EXTERNAL_TRANSIENT, None
    )

    text = settle_bundle_run(db, run)

    assert text == (
        "Bundle verdict: transient\nCause: solve failed: external-transient\n"
        "Manifest: runs/1/manifest.json (session artifact)"
    )
    (finding,) = read_manifest(project, session.id, 1)["findings"]
    assert finding["code"] == "external-transient"


@pytest.mark.parametrize("cause_class", [RunJobCauseClass.RESOURCE_KILL, None])
def test_settle_bundle_run_other_failed_job_causes_settle_fail(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    cause_class: RunJobCauseClass | None,
) -> None:
    run, project, session = _failed_run_with_job(db, tmp_path, cause_class, "oom")

    text = settle_bundle_run(db, run)

    assert text == (
        "Bundle verdict: fail\nManifest: runs/1/manifest.json (session artifact)"
    )
    assert read_manifest(project, session.id, 1)["findings"] == []
