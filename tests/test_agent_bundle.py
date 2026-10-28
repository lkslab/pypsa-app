"""submit_bundle: turning a verified bundle into a dispatched app run.

`gate_bundle`/`build_run_spec` are exercised as pure functions over a
registered project's workdir carrying fixture artifacts. The route is
exercised through the back-channel with a minted turn token and a fake
`pixi` shim.
"""

import os
import shutil
import uuid
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session

import pypsa_app.backend.services.agent.bundle as bundle_module
import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    BackendType,
    BundleRunVerdict,
    ComputeBackendRow,
    MonitorKind,
    MonitorState,
    Project,
    Run,
    RunJobCauseClass,
    RunStatus,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.services.agent.bundle import (
    build_run_spec,
    gate_bundle,
    read_manifest,
    settle_bundle_run,
    settle_given_up,
    submit_bundle,
)
from pypsa_app.backend.services.agent.turn_actions import submit_session_bundle
from pypsa_app.backend.tasks.settle_job import execute_settle
from pypsa_app.backend.workdir.networks import record_dest
from pypsa_app.backend.workdir.paths import (
    MANIFEST_NAME,
    bundle_run_file,
    bundle_run_reldir,
    create_session_dir,
    project_dir,
)
from pypsa_app.backend.workdir.record import convert_to_record
from tests.helpers.bundle import (
    MODEL,
    bundle_run,
    failed_run_with_job,
    local_git_repo,
    registered_project,
    write_manifest,
)
from tests.helpers.jobs import drain_jobs
from tests.helpers.users import editor_access

KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
FIXTURE_NETWORK = Path(__file__).parent / "fixtures" / "networks" / "eur_mini.nc"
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
    return app_factory(mode="server", knowledge_root=KNOWLEDGE_ROOT)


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


FIXTURE_URL = "http://gitserver/workflow.git"


# --- gate_bundle / build_run_spec (pure functions) ---------------------------


def test_gate_bundle_passes(app: FastAPI, db: Session, tmp_path: Path) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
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
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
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

    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session)

    with pytest.raises(UnprocessableError):
        gate_bundle(session)


def test_gate_bundle_code_change_fails_kind_not_executable(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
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

    with pytest.raises(UnprocessableError, match="kind-not-executable"):
        gate_bundle(session)


def test_gate_bundle_extraction_while_exec_inactive_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    (repo / "extract.py").write_text("import argparse\n")
    project = registered_project(db, user, repo)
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

    with pytest.raises(UnprocessableError, match="extraction-disabled"):
        gate_bundle(session)


def test_gate_bundle_missing_extraction_script_fails(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A property, so it is patched on the class.
    monkeypatch.setattr(
        settings_module.Settings, "exec_active", property(lambda _: True)
    )
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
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

    with pytest.raises(UnprocessableError, match="script-missing"):
        gate_bundle(session)


def test_gate_bundle_failing_specs_gate_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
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

    with pytest.raises(UnprocessableError, match="key-missing"):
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
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    _write_passing_session(db, project, session, _specs_citing_bundle("assumptions"))

    with pytest.raises(UnprocessableError, match="specs-key-unsettled"):
        gate_bundle(session)


def test_gate_bundle_accepts_a_specs_citation_of_a_settled_key(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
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
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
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
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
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
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo, workflow_url=FIXTURE_URL)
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
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo, workflow_url=FIXTURE_URL)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session, _bundle_text())

    with pytest.raises(UnprocessableError) as exc:
        gate_bundle(session)

    assert "model-mismatch" in exc.value.detail
    assert "bundle model 'pypsa-eur' but the project's workflow is 'workflow'" in (
        exc.value.detail
    )


def test_gate_bundle_extraction_with_no_verify_network_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    repo = local_git_repo(tmp_path)
    (repo / "extract.py").write_text("import argparse\n")
    user = db.scalar(select(User).where(User.username == "system"))
    project = registered_project(db, user, repo, workflow_url=FIXTURE_URL)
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

    with pytest.raises(UnprocessableError, match="verify-missing"):
        gate_bundle(session)


def test_gate_bundle_network_asserts_with_no_verify_network_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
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

    with pytest.raises(UnprocessableError, match="verify-missing"):
        gate_bundle(session)


def test_gate_bundle_collected_only_verify_network_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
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

    with pytest.raises(UnprocessableError, match="verify-missing"):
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
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo, workflow_url=FIXTURE_URL)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_unprofiled_bundle_text())
    run = bundle_run(db, user=user, project=project, session_id=session.id)
    write_manifest(project, session.id, 1, run, verify=[])

    row = settle_bundle_run(db, run)

    assert row.verdict == "pass"
    assert row.verdict == "pass"
    assert {
        "level": "skip",
        "code": "no-network-declared",
        "msg": "no verify network declared -- post-run network checks skipped",
    } in row.findings


def test_build_run_spec_renders_invocation_extra_targets(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    invocation = {"extra_targets": ["results/extra_{scenario.clusters}.nc"]}
    _write_passing_session(db, project, session, _bundle_text(invocation=invocation))

    spec = build_run_spec(session)

    assert "results/extra_5.nc" in spec.targets


# --- submit_bundle / route ----------------------------------------------------


async def test_submit_bundle_dispatches_a_run(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session, _bundle_text())
    backend = _add_backend(db)

    run, index = await submit_bundle(
        db, access=editor_access(project, user), session=session, backend=backend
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
        db, access=editor_access(project, user), session=session, backend=backend
    )
    assert second_index == 2
    assert second_run.id != run.id


async def test_submit_bundle_pull_is_the_files_pull_plus_anchored_verify_paths(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    (repo / "pypsa-app.yaml").write_text("pull: [logs/**]\nkeep: [/resources/]\n")
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session, _bundle_text())
    backend = _add_backend(db)

    run, index = await submit_bundle(
        db, access=editor_access(project, user), session=session, backend=backend
    )

    verify = [e["path"] for e in read_manifest(project, session.id, index)["verify"]]
    assert RENDERED_TARGET in verify
    assert run.pull == ["logs/**", *(f"/{p}" for p in verify)]
    assert run.keep == ["/resources/"]


async def test_submit_bundle_without_a_layout_file_pulls_everything(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session, _bundle_text())
    backend = _add_backend(db)

    run, _ = await submit_bundle(
        db, access=editor_access(project, user), session=session, backend=backend
    )

    assert run.pull is None
    assert run.keep == []


async def test_submit_bundle_on_hpc_backend_raises(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    backend = _add_backend(db, name="remote", local=False)

    with pytest.raises(UnprocessableError, match="local backend"):
        await submit_bundle(
            db, access=editor_access(project, user), session=session, backend=backend
        )


def _bundle_session(
    db: Session, tmp_path: Path, bundle: str | None = None
) -> tuple[User, Project, AgentSession]:
    user = add_user(db, UserRole.ADMIN)
    project = registered_project(db, user, local_git_repo(tmp_path))
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    _write_passing_session(db, project, session, bundle)
    return user, project, session


async def test_session_bundle_submit_returns_the_manifest_path_and_arms_a_monitor(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session = _bundle_session(db, tmp_path, _bundle_text())
    _add_backend(db)

    body = await submit_session_bundle(
        db, editor_access(project, user), session, backend=None
    )

    assert body.name == "bundle-o1"
    assert body.model == MODEL
    assert body.manifest_path == "runs/1/manifest.json"
    assert RENDERED_TARGET in body.targets
    assert body.ref == f':run{{id="{body.run_id}"}}'
    with new_session() as fresh:
        monitor = fresh.get(AgentMonitor, body.monitor_id)
        assert monitor is not None
        assert monitor.session_id == session.id
        assert monitor.subject_id == body.run_id
        assert monitor.kind == MonitorKind.RUN
        assert monitor.name == "bundle-o1"
        assert monitor.state == MonitorState.ARMED


async def test_session_bundle_submit_with_no_bundle_yet_is_refused(
    db: Session, tmp_path: Path
) -> None:

    user, project, session = _bundle_session(db, tmp_path)
    _add_backend(db)

    with pytest.raises(UnprocessableError):
        await submit_session_bundle(
            db, editor_access(project, user), session, backend=None
        )


async def test_session_bundle_submit_on_an_hpc_backend_is_the_local_only_refusal(
    db: Session, tmp_path: Path
) -> None:
    user, project, session = _bundle_session(db, tmp_path, _bundle_text())
    _add_backend(db, name="remote", local=False)

    with pytest.raises(UnprocessableError, match="local backend"):
        await submit_session_bundle(
            db, editor_access(project, user), session, backend=None
        )


async def test_session_bundle_submit_beside_a_cluster_lands_on_local(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    """No backend named, with the local one beside a cluster, picks local."""
    user, project, session = _bundle_session(db, tmp_path, _bundle_text())
    local = _add_backend(db)
    _add_backend(db, name="zecm", local=False)

    body = await submit_session_bundle(
        db, editor_access(project, user), session, backend=None
    )

    assert db.get(Run, body.run_id).backend_id == local.id


async def test_session_bundle_submit_naming_a_cluster_is_the_local_only_refusal(
    db: Session, tmp_path: Path
) -> None:
    user, project, session = _bundle_session(db, tmp_path, _bundle_text())
    _add_backend(db)
    _add_backend(db, name="zecm", local=False)

    with pytest.raises(UnprocessableError, match="local backend"):
        await submit_session_bundle(
            db, editor_access(project, user), session, backend="zecm"
        )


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


def test_settle_bundle_run_pass_writes_the_verdict_row_and_leaves_the_manifest(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    # Verifying at the prepared stage gives a clean pass, since the solved
    # stage for this variant also carries a failing and a raising assert.
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/prepared.nc")
    run = bundle_run(db, user=user, project=project, session_id=session.id)
    write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "prepared", "path": "results/networks/prepared.nc"}],
    )

    manifest_before = read_manifest(project, session.id, 1)

    row = settle_bundle_run(db, run)
    db.commit()

    assert row.run_id == run.id
    assert row.verdict == "pass"
    assert "assert-pass" in [f["code"] for f in row.findings]
    assert db.get(BundleRunVerdict, run.id) is not None
    manifest = read_manifest(project, session.id, 1)
    assert "verdict" not in manifest
    assert manifest == manifest_before


@pytest.mark.parametrize("status", [RunStatus.COMPLETED, RunStatus.FAILED])
def test_settle_bundle_run_holds_no_transaction_after_resolving_reads(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: RunStatus,
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    run = bundle_run(
        db, user=user, project=project, session_id=session.id, status=status
    )
    write_manifest(project, session.id, 1, run, verify=[])

    seen: list[bool] = []
    original_write = bundle_module._write_verdict
    original_completed = bundle_module._settle_completed

    def spy_write(*args, **kwargs):
        seen.append(db.in_transaction())
        return original_write(*args, **kwargs)

    def spy_completed(*args, **kwargs):
        seen.append(db.in_transaction())
        return original_completed(*args, **kwargs)

    monkeypatch.setattr(bundle_module, "_write_verdict", spy_write)
    monkeypatch.setattr(bundle_module, "_settle_completed", spy_completed)

    settle_bundle_run(db, run)

    assert seen
    assert not any(seen)


def test_settle_bundle_run_failing_assert_settles_fail(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/solved.nc")
    run = bundle_run(db, user=user, project=project, session_id=session.id)
    write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "solved", "path": "results/networks/solved.nc"}],
    )

    row = settle_bundle_run(db, run)

    assert row.verdict == "fail"
    assert "offshore DC wind generators should appear" in str(row.findings)

    assert row.verdict == "fail"
    codes = [f["code"] for f in row.findings]
    assert "assert-failed" in codes
    assert "assert-error" in codes


def test_settle_bundle_run_missing_solved_falls_back_to_prepared(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/prepared.nc")
    run = bundle_run(db, user=user, project=project, session_id=session.id)
    write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[
            {"stage": "solved", "path": "results/networks/solved.nc"},
            {"stage": "prepared", "path": "results/networks/prepared.nc"},
        ],
    )

    row = settle_bundle_run(db, run)

    findings = row.findings
    assert any(
        f["level"] == "warn"
        and f["code"] == "artifact-missing"
        and f["msg"] == "results/networks/solved.nc"
        for f in findings
    )
    assert any(f["code"] == "assert-pass" for f in findings)
    assert row.verdict == "pass"


def test_settle_bundle_run_directory_verify_path_is_artifact_missing(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    (project_dir(project) / "results" / "networks" / "solved.nc").mkdir(parents=True)
    run = bundle_run(db, user=user, project=project, session_id=session.id)
    write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "solved", "path": "results/networks/solved.nc"}],
    )

    row = settle_bundle_run(db, run)

    findings = row.findings
    assert any(f["code"] == "artifact-missing" for f in findings)


def test_settle_bundle_run_unconverted_network_fails_network_missing(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/prepared.nc", convert=False)
    run = bundle_run(db, user=user, project=project, session_id=session.id)
    write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "prepared", "path": "results/networks/prepared.nc"}],
    )

    row = settle_bundle_run(db, run)

    assert row.verdict == "fail"
    assert any(
        f["code"] == "network-missing"
        and f["msg"] == "the network has no current record"
        for f in row.findings
    )


def test_settle_bundle_run_stale_record_fails_network_missing(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/prepared.nc")
    source = project_dir(project) / "results/networks/prepared.nc"
    stat = source.stat()
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    run = bundle_run(db, user=user, project=project, session_id=session.id)
    write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "prepared", "path": "results/networks/prepared.nc"}],
    )

    row = settle_bundle_run(db, run)

    assert row.verdict == "fail"
    assert any(f["code"] == "network-missing" for f in row.findings)


def test_settle_bundle_run_no_network_at_all_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    run = bundle_run(db, user=user, project=project, session_id=session.id)
    write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "solved", "path": "results/networks/solved.nc"}],
    )

    row = settle_bundle_run(db, run)

    assert row.verdict == "fail"

    assert row.verdict == "fail"
    assert any(f["code"] == "no-network" for f in row.findings)


def test_settle_bundle_run_failed_status_settles_fail_and_writes_manifest(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    run = bundle_run(
        db, user=user, project=project, session_id=session.id, status=RunStatus.FAILED
    )
    write_manifest(project, session.id, 1, run, verify=[])

    row = settle_bundle_run(db, run)

    assert row.verdict == "fail"
    assert row.findings == []


def test_settle_bundle_run_crashed_status_settles_infra_error_and_writes_manifest(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    run = bundle_run(
        db, user=user, project=project, session_id=session.id, status=RunStatus.CRASHED
    )
    write_manifest(project, session.id, 1, run, verify=[])

    row = settle_bundle_run(db, run)

    assert row.verdict == "infra-error"
    assert row.findings == []


def test_settle_bundle_run_missing_manifest_settles_infra_error(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """No manifest.json was ever written for this index, so read_manifest raises."""
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    run = bundle_run(db, user=user, project=project, session_id=session.id)

    row = settle_bundle_run(db, run)

    assert row.verdict == "infra-error"
    (finding,) = row.findings
    assert finding["code"] == "manifest-unreadable"
    assert "runs/1/manifest.json" in finding["msg"]
    assert str(project_dir(project)) not in finding["msg"]


def test_settle_bundle_run_corrupt_manifest_settles_infra_error(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """Invalid bytes on disk raise UnicodeDecodeError or JSONDecodeError, which
    settlement must catch and return instead of raising."""
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    run = bundle_run(db, user=user, project=project, session_id=session.id)
    bundle_run_file(project, session.id, 1, MANIFEST_NAME).write_bytes(
        b"\xff\xfe not valid json or utf-8"
    )

    row = settle_bundle_run(db, run)

    assert row.verdict == "infra-error"
    assert row.findings[0]["code"] in ("manifest-unreadable", "project-missing")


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

    row = settle_bundle_run(db, run)

    assert row.verdict == "infra-error"
    assert row.findings[0]["code"] in ("manifest-unreadable", "project-missing")


def test_settle_bundle_run_collected_only_verify_path_does_not_fail_no_network(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    collected = project_dir(project) / "results" / "summary.csv"
    collected.parent.mkdir(parents=True, exist_ok=True)
    collected.write_text("carrier,capacity\n")
    run = bundle_run(db, user=user, project=project, session_id=session.id)
    write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "collected", "path": "results/summary.csv"}],
    )

    row = settle_bundle_run(db, run)

    assert row.verdict == "pass"
    assert not any(f["code"] == "no-network" for f in row.findings)


def test_settle_bundle_run_extraction_runs_and_validates_outputs(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        settings_module.Settings, "exec_active", property(lambda _: True)
    )
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    (repo / "extract.py").write_text(EXTRACTION_PASS_SCRIPT)
    project = registered_project(db, user, repo)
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
    run = bundle_run(db, user=user, project=project, session_id=session.id)
    write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "prepared", "path": "results/networks/prepared.nc"}],
    )

    row = settle_bundle_run(db, run)

    outdir = bundle_run_file(project, session.id, 1, "extraction")
    assert (outdir / "result.csv").is_file()

    codes = [f["code"] for f in row.findings]
    assert "script-ran" in codes
    assert "output" in codes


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
    run, _project, _session = failed_run_with_job(
        db, tmp_path, cause_class, "HTTP 503 from the data server"
    )

    row = settle_bundle_run(db, run)

    assert row.cause == "HTTP 503 from the data server"
    assert row.verdict == verdict
    (finding,) = row.findings
    assert finding["code"] == cause_class.value
    assert finding["level"] == "warn"
    assert "HTTP 503 from the data server" in finding["msg"]


def test_settle_bundle_run_transient_without_a_cause_text_still_names_one(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    run, _project, _session = failed_run_with_job(
        db, tmp_path, RunJobCauseClass.EXTERNAL_TRANSIENT, None
    )

    row = settle_bundle_run(db, run)

    assert row.verdict == "transient"
    assert row.cause == "solve failed: external-transient"
    (finding,) = row.findings
    assert finding["code"] == "external-transient"


@pytest.mark.parametrize("cause_class", [RunJobCauseClass.RESOURCE_KILL, None])
def test_settle_bundle_run_other_failed_job_causes_settle_fail(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    cause_class: RunJobCauseClass | None,
) -> None:
    run, _project, _session = failed_run_with_job(db, tmp_path, cause_class, "oom")

    row = settle_bundle_run(db, run)

    assert row.verdict == "fail"
    assert row.cause is None
    assert row.findings == []


def test_settle_bundle_run_cancelled_status_settles_infra_error_with_cause(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    run, _project, _session = failed_run_with_job(db, tmp_path, None)
    run.status = RunStatus.CANCELLED
    db.commit()

    row = settle_bundle_run(db, run)

    assert row.verdict == "infra-error"
    assert row.cause == "The run was cancelled before it finished"
    assert row.findings == []


def test_settle_given_up_writes_an_infra_error_row(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    run, _project, _session = failed_run_with_job(db, tmp_path, None)

    settle_given_up(db, run.id, 4)
    db.commit()

    row = db.get(BundleRunVerdict, run.id)
    assert row is not None
    assert row.verdict == "infra-error"
    assert row.cause == "settlement gave up after 4 attempts"
    assert row.findings == []


def test_execute_settle_writes_a_pass_row_and_is_idempotent(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    project = registered_project(db, user, local_git_repo(tmp_path))
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    (create_session_dir(project, session.id) / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/prepared.nc")
    run = bundle_run(db, user=user, project=project, session_id=session.id)
    write_manifest(
        project,
        session.id,
        1,
        run,
        verify=[{"stage": "prepared", "path": "results/networks/prepared.nc"}],
    )
    jobs.enqueue(db, "settle", run.id, group_key=f"run:{run.id}")
    db.commit()
    manifest_before = read_manifest(project, session.id, 1)

    assert drain_jobs(kinds=("settle",)) == 1
    db.expire_all()
    row = db.get(BundleRunVerdict, run.id)
    assert row is not None
    assert row.verdict == "pass"
    assert "assert-pass" in [f["code"] for f in row.findings]
    assert read_manifest(project, session.id, 1) == manifest_before
    assert jobs.open_job(db, "settle", run.id) is None

    execute_settle(run.id)
    db.expire_all()
    assert len(db.scalars(select(BundleRunVerdict)).all()) == 1


def test_execute_settle_of_a_missing_run_only_closes_the_job(
    app: FastAPI, db: Session
) -> None:
    run_id = uuid.uuid4()
    jobs.enqueue(db, "settle", run_id, group_key=f"run:{run_id}")
    db.commit()

    assert drain_jobs(kinds=("settle",)) == 1

    db.expire_all()
    assert jobs.open_job(db, "settle", run_id) is None
    assert db.scalars(select(BundleRunVerdict)).all() == []
