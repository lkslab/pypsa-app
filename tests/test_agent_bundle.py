"""submit_bundle: turning a verified bundle into one run carrying every scenario.

`gate_bundle`, `build_submission` and `preview_submission` are exercised as
pure functions over a registered project's workdir carrying fixture
artifacts. The route is exercised through the back-channel with a minted turn token, the
`_eager_flow_runs` seam and a fake `pixi` shim so a local dispatch actually
completes.
"""

import asyncio
import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.models import (
    AgentMessage,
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
    RunJobStatus,
    RunStatus,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.referee.verdict import Verdict
from pypsa_app.backend.services.agent.bundle import (
    BundleError,
    BundleRunKey,
    RunPlace,
    build_submission,
    bundle_run_key,
    bundle_run_submission,
    gate_bundle,
    latest_settled_submission,
    oracle_run_ids,
    preview_submission,
    read_manifest,
    settle_bundle_run,
    submit_bundle,
)
from pypsa_app.backend.services.agent.model_profile import PROFILES, sharing_decision
from pypsa_app.backend.services.agent.monitors import Delivery, arm_monitor
from pypsa_app.backend.services.agent.resume import start_resume_turn
from pypsa_app.backend.services.projects.workdir import (
    create_session_dir,
    project_dir,
    submission_dir,
    submission_file_relpath,
)
from pypsa_app.backend.settings import API_V1_PREFIX, settings
from pypsa_app.backend.utils.agent_token import mint_turn_token
from tests.helpers.git import MODEL_SNAKEFILE, clone_into, git, init_repo

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


def _fired_run_delivery(db: Session, session: AgentSession, run: Run) -> Delivery:
    """A run monitor on `run`, fired, claimed as the session's delivery: what
    the tick hands `start_resume_turn` once the submission settles."""
    monitor = arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.configfile or "bundle",
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.outcome = {
        "status": run.status.value,
        "exit_code": run.exit_code,
        "status_reason": None,
    }
    db.commit()
    return Delivery(session_id=session.id, monitor_ids=[monitor.id])


KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
FIXTURE_NETWORK = Path(__file__).parent / "fixtures" / "networks" / "eur_mini.nc"
MODEL = "pypsa-eur"
# What the profile renders the study's solved network target to.
RENDERED_TARGET = "results/study/networks/solved_2040.nc"
STUDY = BundleRunKey(submission=1)
FLAGS = PROFILES["pypsa-eur"].flags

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


def _specs(**extra: Any) -> str:
    doc = yaml.safe_load(GOOD_SPECS)
    for key, value in extra.items():
        doc["keys"][key] = {"value": value, "why": f"{key} agreed"}
    return yaml.safe_dump(doc)


def _change(key: str, value: Any, book: str, card: str, rung: str = "L1") -> dict:
    return {
        "kind": "config",
        "payload": {"key": key, "value": value},
        "justified_by": {"book": book, "card": card, "rung": rung},
    }


def _frame(key: str, value: Any, specs_key: str) -> dict:
    return _change(key, value, "specs", specs_key, "L0")


FRAME_CHANGES = [
    _frame("countries", ["DE"], "countries"),
    _frame("foresight", "overnight", "foresight"),
    _frame("planning_horizons", [2040], "planning_horizons"),
    _frame("clustering.cluster_network.n_clusters", 5, "spatial_resolution"),
    _frame("clustering.temporal.averaging", "168h", "temporal_resolution"),
    _frame("co2_budget.upper", None, "emissions_target"),
]
LEVER = _change(
    "renewable.onwind.capacity_per_sqkm", 4.0, "generation_conversion", "wind"
)


def _bundle_doc(
    *,
    invocation: dict | None = None,
    changes: list[dict] | None = None,
    extra_changes: list[dict] | None = None,
    extraction: list[dict] | None = None,
    scenarios: list[dict] | None = None,
    methods: list[str] | None = None,
) -> dict:
    doc: dict = {
        "schema_version": "1",
        "problem": "test bundle",
        "model": "pypsa-eur",
        "version_anchor": {"ref": "abc123", "date": "2026-01-01"},
        "methods": methods or [],
        "iterations": [
            {
                "id": 1,
                "trigger": {"kind": "initial"},
                "changes": [
                    *(changes if changes is not None else [*FRAME_CHANGES, LEVER]),
                    *(extra_changes or []),
                ],
                "scenarios": scenarios or [],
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
    sdir: Path, bundle_text: str | None = None, specs_text: str = GOOD_SPECS
) -> None:
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "specs.yaml").write_text(specs_text)
    if bundle_text is not None:
        (sdir / "bundle.yaml").write_text(bundle_text)


# --- workdir fixtures ---------------------------------------------------------

_DEFAULT_CONFIG = {
    "run": {"name": ""},
    "countries": ["AT", "DE"],
    "foresight": "overnight",
    "planning_horizons": [2050],
    "clustering": {
        "cluster_network": {"n_clusters": 50},
        "temporal": {"averaging": False},
    },
    "co2_budget": {"upper": {2050: 0.0}},
    "renewable": {"onwind": {"capacity_per_sqkm": 3.0}},
    "solving": {"options": {"load_shedding": False}, "solver": {"name": "gurobi"}},
}
# Open at the root like pypsa-eur's own schema: a key the schema does not
# name is admitted only when the default config carries it.
_DEFAULT_SCHEMA = {
    "additionalProperties": True,
    "properties": {
        "clustering": {
            "additionalProperties": True,
            "properties": {
                "temporal": {
                    "properties": {
                        "averaging": {
                            "anyOf": [
                                {"const": False, "type": "boolean"},
                                {"type": "string"},
                            ]
                        }
                    }
                }
            },
        }
    },
}
_CONSUMERS = """
countries = cfg["countries"]
foresight = cfg["foresight"]
horizons = cfg["planning_horizons"]
n = cfg["clustering"]["cluster_network"]["n_clusters"]
avg = cfg["clustering"]["temporal"]["averaging"]
cap = cfg["co2_budget"]["upper"]
shed = cfg["solving"]["options"]["load_shedding"]
name = cfg["run"]["name"]
"""


def _local_git_repo(tmp_path: Path) -> Path:
    return init_repo(
        tmp_path / "repo",
        {
            "Snakefile": MODEL_SNAKEFILE,
            "config/config.default.yaml": yaml.safe_dump(_DEFAULT_CONFIG),
            "config/schema.default.json": json.dumps(_DEFAULT_SCHEMA),
            "scripts/build_renewable_profiles.py": (
                "cap = cfg['renewable']['onwind']['capacity_per_sqkm']\n"
            ),
            "scripts/_helpers.py": _CONSUMERS,
        },
    )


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
    app: FastAPI, db: Session, name: str = "local", *, local: bool = True
) -> ComputeBackendRow:
    type_ = BackendType.LOCAL if local else BackendType.SLURM_SSH
    backend = ComputeBackendRow(name=name, type=type_, is_active=True)
    db.add(backend)
    db.commit()
    app.state.backend_registry.register(backend)
    return backend


def _registered_project(db: Session, user: User, repo: Path) -> Project:
    project = Project(name="p", path=str(repo))
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def _system_session(db: Session, tmp_path: Path) -> tuple[User, Project, AgentSession]:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return user, project, session


def _provisioned_project(db: Session, user: User, repo: Path) -> Project:
    """An app-provisioned project whose checkout is a clone of `repo`,
    pinned at its HEAD: the only kind of project an overlay is applied to."""
    project = Project(name="p", path=None)
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    sha = clone_into(repo, project_dir(project))
    project.workflow_url = str(repo)
    project.workflow_sha = sha
    db.commit()
    db.refresh(project)
    return project


def _provisioned_session(
    db: Session, tmp_path: Path
) -> tuple[User, Project, AgentSession]:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = _provisioned_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return user, project, session


def _mint_turn(db: Session, user: User, project: Project) -> tuple[str, AgentSession]:
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.flush()
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return mint_turn_token(user.id, turn.id), session


# --- gate_bundle / build_submission (pure functions) --------------------------


def test_gate_bundle_passes_with_the_frame_in_the_bundle(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())

    gated = gate_bundle(project, session.id)

    assert gated.bundle.problem == "test bundle"
    assert gated.specs["spatial_resolution"] == 5


def test_gate_bundle_missing_bundle_yaml_raises_artifact_error(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    from pypsa_app.backend.services.agent.artifacts import ArtifactError

    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir)

    with pytest.raises(ArtifactError):
        gate_bundle(project, session.id)


def test_gate_bundle_code_change_in_a_registered_project_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """A registered directory is the user's: nothing is stitched into it."""
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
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
    _write_passing_session(sdir, _bundle_text(extra_changes=extra_changes))

    with pytest.raises(BundleError, match="overlay-registered-project"):
        gate_bundle(project, session.id)


def test_gate_bundle_code_change_in_a_provisioned_project_stages_it(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    extra_changes = [
        {
            "kind": "code",
            "payload": {"file": "scripts/x.py", "content": "x = 1\n"},
            "justified_by": {
                "book": "generation_conversion",
                "card": "wind",
                "rung": "L2",
            },
        }
    ]
    _write_passing_session(sdir, _bundle_text(extra_changes=extra_changes))

    gated = gate_bundle(project, session.id)

    assert list(gated.overlay.files) == ["scripts/x.py"]
    assert gated.overlay.files["scripts/x.py"].mode == "added"
    assert gated.overlay.files["scripts/x.py"].origin == "1/7"


def test_gate_bundle_frame_missing_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """Every settled frame key must land in the bundle; a lever alone fails."""
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text(changes=[LEVER]))

    with pytest.raises(BundleError, match="frame-missing"):
        gate_bundle(project, session.id)


def test_gate_bundle_frame_disagreeing_with_specs_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    changes = [
        c
        if c["payload"]["key"] != "clustering.cluster_network.n_clusters"
        else _frame("clustering.cluster_network.n_clusters", 10, "spatial_resolution")
        for c in FRAME_CHANGES
    ] + [LEVER]
    _write_passing_session(sdir, _bundle_text(changes=changes))

    with pytest.raises(BundleError, match="frame-mismatch"):
        gate_bundle(project, session.id)


def test_gate_bundle_extraction_while_exec_inactive_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    (Path(project.path) / "extract.py").write_text("import argparse\n")
    sdir = create_session_dir(project, session.id)
    extraction = [
        {
            "script": "extract.py",
            "outputs": [],
            "justified_by": {"book": "extraction", "metric": "capacity"},
        }
    ]
    _write_passing_session(sdir, _bundle_text(extraction=extraction))

    with pytest.raises(BundleError, match="extraction-disabled"):
        gate_bundle(project, session.id)


def test_gate_bundle_missing_extraction_script_fails(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Patched on the class since patching the instance field would permanently
    # mark it in __pydantic_fields_set__ and leak into later tests.
    monkeypatch.setattr(type(settings), "agent_exec_active", property(lambda _: True))
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    extraction = [
        {
            "script": "missing.py",
            "outputs": [],
            "justified_by": {"book": "extraction", "metric": "capacity"},
        }
    ]
    _write_passing_session(sdir, _bundle_text(extraction=extraction))

    with pytest.raises(BundleError, match="script-missing"):
        gate_bundle(project, session.id)


def test_gate_bundle_failing_specs_gate_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())
    doc = yaml.safe_load(GOOD_SPECS)
    del doc["keys"]["extraction"]
    (sdir / "specs.yaml").write_text(yaml.safe_dump(doc))

    with pytest.raises(BundleError, match="key-missing"):
        gate_bundle(project, session.id)


def test_build_submission_folds_one_base_config_and_the_scenarios_file(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())

    submission = build_submission(project, session.id, KNOWLEDGE_ROOT, index=1)

    assert [spec.name for spec in submission.scenarios] == ["study"]
    overlay = yaml.safe_load(submission.config_text)
    # The harness's own run block: the scenario list, the scenarios file,
    # the sharing decision.
    assert overlay["run"] == {
        "name": ["study"],
        "scenarios": {
            "enable": True,
            "file": f".pypsa-app/sessions/{session.id}/runs/1/scenarios.yaml",
        },
        "shared_resources": {"policy": "base", "exclude": ["costs_"]},
    }
    assert submission.scenarios_text == "study: {}\n"
    assert overlay["renewable"]["onwind"]["capacity_per_sqkm"] == 4.0
    assert overlay["clustering"]["temporal"]["averaging"] == "168h"
    assert overlay["countries"] == ["DE"]
    # The profile's deployment overlay sits underneath the study.
    assert overlay["solving"]["solver"]["name"] == "highs"
    assert RENDERED_TARGET in submission.targets
    assert "resources/study/networks/composed_2040.nc" in submission.targets
    assert ("solved", RENDERED_TARGET) in submission.scenarios[0].verify
    assert submission.configfile == (
        f".pypsa-app/sessions/{session.id}/runs/1/config.yaml"
    )
    assert submission.snakemake_args == [*FLAGS, *submission.targets]


def test_build_submission_for_a_cluster_starts_from_the_backends_own_facts(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """On a cluster the fold layers the backend's config over the profile's
    and leaves the core count to the cluster's own Snakemake profile."""
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())
    place = RunPlace(
        local=False,
        config={"solving": {"solver": {"name": "gurobi"}, "mem_mb": 24000}},
    )

    submission = build_submission(project, session.id, None, index=1, place=place)

    solving = submission.config["solving"]
    assert solving["solver"] == {"name": "gurobi", "options": "highs-default"}
    assert solving["mem_mb"] == 24000
    assert "--cores" not in submission.snakemake_args
    assert submission.snakemake_args == [
        *PROFILES["pypsa-eur"].cluster_flags,
        *submission.targets,
    ]
    # The profile itself is left as it was.
    assert PROFILES["pypsa-eur"].base_config["solving"]["solver"]["name"] == "highs"


def test_build_submission_writes_only_the_differences_per_scenario(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    scenarios = [
        {"name": "reference", "changes": []},
        {
            "name": "more-wind",
            "changes": [
                _change(
                    "renewable.onwind.capacity_per_sqkm",
                    6.0,
                    "generation_conversion",
                    "wind",
                )
            ],
        },
    ]
    _write_passing_session(
        sdir,
        _bundle_text(scenarios=scenarios),
        _specs(
            scenarios=[
                {"name": "reference", "varies": "reference case"},
                {"name": "more-wind", "varies": "more-wind case"},
            ]
        ),
    )

    submission = build_submission(project, session.id, KNOWLEDGE_ROOT, index=1)

    assert [spec.name for spec in submission.scenarios] == ["reference", "more-wind"]
    config = yaml.safe_load(submission.config_text)
    assert config["run"]["name"] == ["reference", "more-wind"]
    assert config["renewable"]["onwind"] == {"capacity_per_sqkm": 4.0}
    assert yaml.safe_load(submission.scenarios_text) == {
        "reference": {},
        "more-wind": {"renewable": {"onwind": {"capacity_per_sqkm": 6.0}}},
    }
    # The order is the contract: the reference first, as run.name lists it.
    assert submission.scenarios_text.startswith("reference:")
    reference, more_wind = submission.scenarios
    assert "results/reference/networks/solved_2040.nc" in reference.targets
    assert "results/more-wind/networks/solved_2040.nc" in more_wind.targets
    assert submission.targets == [*reference.targets, *more_wind.targets]
    # renewable.* is read before the scenarios split, so nothing is shared.
    assert submission.sharing.policy is False
    assert submission.sharing.unshared_keys == ["renewable.onwind.capacity_per_sqkm"]
    assert config["run"]["shared_resources"] == {"policy": False, "exclude": []}


def test_build_submission_shares_the_stack_when_scenarios_differ_after_clustering(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    scenarios = [
        {"name": "reference", "changes": []},
        {
            "name": "tight",
            "changes": [_frame("co2_budget.upper", {2040: 0.1}, "emissions_target")],
        },
    ]
    _write_passing_session(
        sdir,
        _bundle_text(scenarios=scenarios),
        _specs(
            scenarios=[
                {"name": "reference", "varies": "reference case"},
                {"name": "tight", "varies": "a tight cap"},
            ]
        ),
    )

    submission = build_submission(project, session.id, KNOWLEDGE_ROOT, index=1)

    assert submission.sharing.policy == "base"
    assert submission.sharing.exclude == ["costs_"]
    assert submission.sharing.unshared_keys == []
    assert yaml.safe_load(submission.scenarios_text)["tight"] == {
        "co2_budget": {"upper": {2040: 0.1}}
    }


@pytest.mark.parametrize(
    ("keys", "policy", "unshared"),
    [
        ([], "base", []),
        (["co2_budget.upper", "solving.options.load_shedding"], "base", []),
        (["electricity.max_hours"], False, ["electricity.max_hours"]),
        # A change to a whole block covers every key under it.
        (["electricity"], False, ["electricity"]),
        # A sibling under a partly shared block stays shareable.
        (["electricity.co2limit"], "base", []),
        (
            ["clustering.cluster_network.n_clusters"],
            False,
            ["clustering.cluster_network.n_clusters"],
        ),
        (["sector.heating", "co2_budget.upper"], False, ["sector.heating"]),
    ],
)
def test_sharing_decision_prefix_boundaries(
    keys: list[str], policy: object, unshared: list[str]
) -> None:
    decision = sharing_decision(PROFILES["pypsa-eur"], keys)

    assert decision.policy == policy
    assert decision.unshared_keys == unshared
    assert decision.exclude == (["costs_"] if policy == "base" else [])
    assert decision.reason


def test_preview_submission_returns_the_gate_verdict_without_writing(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text(changes=[LEVER]))

    failing = preview_submission(project, session.id, KNOWLEDGE_ROOT)

    assert failing.submission is None
    assert "frame-missing" in [f.code for f in failing.verdict.findings]
    assert not (sdir / "runs").exists()

    _write_passing_session(sdir, _bundle_text())

    passing = preview_submission(project, session.id, KNOWLEDGE_ROOT)

    assert passing.submission is not None
    assert not passing.verdict.failed
    assert passing.submission.index == 1
    built = build_submission(project, session.id, KNOWLEDGE_ROOT, index=1)
    assert passing.submission.config_text == built.config_text
    assert passing.submission.scenarios_text == built.scenarios_text
    assert passing.submission.sharing == built.sharing
    assert not (sdir / "runs").exists()


def test_gate_bundle_scenarios_disagreeing_with_specs_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    scenarios = [{"name": "reference", "changes": []}, {"name": "b", "changes": []}]
    _write_passing_session(sdir, _bundle_text(scenarios=scenarios))

    with pytest.raises(BundleError, match="scenarios-mismatch"):
        gate_bundle(project, session.id)


def test_build_submission_folds_method_entries_under_the_bundle(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(
        sdir,
        _bundle_text(methods=["load-shedding"]),
        _specs(methods=["load-shedding"]),
    )

    submission = build_submission(project, session.id, KNOWLEDGE_ROOT, index=1)

    assert submission.config["solving"]["options"]["load_shedding"] is True
    assert submission.methods == ["load-shedding"]


def test_build_submission_stages_a_method_payload(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """A cited method's payload arrives through the fold like its config
    entries: the new rule verbatim, the Snakefile patched at the pin."""
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(
        sdir, _bundle_text(methods=["patched"]), _specs(methods=["patched"])
    )

    submission = build_submission(project, session.id, KNOWLEDGE_ROOT, index=1)

    assert submission.config["solving"]["options"]["load_shedding"] is True
    files = submission.overlay.files
    assert list(files) == ["Snakefile", "rules/patched.smk"]
    assert files["Snakefile"].mode == "modified"
    assert 'include: "rules/patched.smk"' in files["Snakefile"].content
    assert files["rules/patched.smk"].mode == "added"
    assert files["rules/patched.smk"].origin == "methods/patched/payload"
    assert submission.overlay.sha == project.workflow_sha
    # Staging never writes.
    assert not (project_dir(project) / "rules").exists()
    assert git("status", "--porcelain", cwd=project_dir(project)) == ""


def test_build_submission_applies_a_shared_payload_once(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    methods = ["patched", "shared"]
    _write_passing_session(sdir, _bundle_text(methods=methods), _specs(methods=methods))

    submission = build_submission(project, session.id, KNOWLEDGE_ROOT, index=1)

    assert list(submission.overlay.files) == ["Snakefile", "rules/patched.smk"]


def test_gate_bundle_method_with_a_prose_code_entry_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(
        sdir, _bundle_text(methods=["prose-code"]), _specs(methods=["prose-code"])
    )

    with pytest.raises(BundleError, match="method-not-executable"):
        gate_bundle(project, session.id)


def test_gate_bundle_method_without_a_payload_tree_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(
        sdir, _bundle_text(methods=["no-tree"]), _specs(methods=["no-tree"])
    )

    with pytest.raises(BundleError, match="payload-missing"):
        gate_bundle(project, session.id)


def test_gate_bundle_data_change_needs_its_session_file(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    data_change = {
        "kind": "data",
        "payload": {"target": "data/minmax.csv", "source": "minmax.csv"},
        "justified_by": {"book": "generation_conversion", "card": "wind", "rung": "L3"},
    }
    _write_passing_session(sdir, _bundle_text(extra_changes=[data_change]))

    with pytest.raises(BundleError, match="data-source-missing"):
        gate_bundle(project, session.id)

    (sdir / "files").mkdir()
    (sdir / "files" / "minmax.csv").write_text("country,carrier,min\nES,solar,76000\n")

    gated = gate_bundle(project, session.id)

    assert gated.overlay.files["data/minmax.csv"].content.startswith("country,")
    assert gated.overlay.files["data/minmax.csv"].mode == "added"


def test_build_submission_renders_invocation_extra_targets(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    invocation = {
        "extra_targets": ["results/extra_{clustering.cluster_network.n_clusters}.nc"]
    }
    _write_passing_session(sdir, _bundle_text(invocation=invocation))

    submission = build_submission(project, session.id, KNOWLEDGE_ROOT, index=1)

    assert "results/extra_5.nc" in submission.targets


# --- submit_bundle / route ----------------------------------------------------


@pytest.mark.prefect
async def test_submit_bundle_dispatches_one_run_for_the_whole_set(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    scenarios = [{"name": "reference", "changes": []}, {"name": "tight", "changes": []}]
    _write_passing_session(
        sdir,
        _bundle_text(scenarios=scenarios),
        _specs(
            scenarios=[
                {"name": "reference", "varies": "reference case"},
                {"name": "tight", "varies": "tight case"},
            ]
        ),
    )
    _add_backend(app, db)

    submitted = await submit_bundle(
        db,
        user=user,
        session=session,
        project=project,
        registry=app.state.backend_registry,
    )

    run, submission = submitted.run, submitted.submission
    assert submission.index == 1
    assert bundle_run_key(run.configfile or "") == BundleRunKey(1)
    assert run.kind == "bundle"
    assert run.agent_session_id == session.id
    assert run.configfile == f".pypsa-app/sessions/{session.id}/runs/1/config.yaml"
    args = run.snakemake_args or []
    # Local execution needs a core count; the profile's flags ride along,
    # then every scenario's targets.
    assert args[: len(FLAGS)] == FLAGS
    assert "results/reference/networks/solved_2040.nc" in args
    assert "results/tight/networks/solved_2040.nc" in args
    # Results and logs by default, plus the verify paths the settlement reads.
    pull = run.pull or []
    assert pull[:2] == ["/results/**", "/logs/**"]
    assert "/resources/reference/networks/composed_2040.nc" in pull
    assert "/resources/tight/networks/composed_2040.nc" in pull
    workdir = project_dir(project)
    cfg = yaml.safe_load((workdir / run.configfile).read_text())
    assert cfg["run"]["name"] == ["reference", "tight"]
    assert cfg["run"]["scenarios"] == {
        "enable": True,
        "file": submission.scenarios_file,
    }
    assert yaml.safe_load((workdir / submission.scenarios_file).read_text()) == {
        "reference": {},
        "tight": {},
    }

    manifest = read_manifest(project, session.id, 1)
    assert manifest["version"] == 4
    assert manifest["overlay"] == {
        "sha": "",
        "digest": submission.overlay.digest(),
        "files": [],
    }
    assert manifest["run_id"] == str(run.id)
    assert manifest["run_names"] == ["reference", "tight"]
    assert manifest["shared_resources"]["policy"] == "base"
    assert [s["name"] for s in manifest["scenarios"]] == ["reference", "tight"]
    assert {"stage": "solved", "path": "results/tight/networks/solved_2040.nc"} in (
        manifest["scenarios"][1]["verify"]
    )
    assert manifest["verdict"] is None
    assert submitted.manifest_path == "runs/1/manifest.json"
    assert sorted(p.name for p in submission_dir(project, session.id, 1).iterdir()) == [
        "config.yaml",
        "manifest.json",
        "scenarios.yaml",
    ]

    second = await submit_bundle(
        db,
        user=user,
        session=session,
        project=project,
        registry=app.state.backend_registry,
    )
    assert second.submission.index == 2
    assert second.run.configfile == (
        f".pypsa-app/sessions/{session.id}/runs/2/config.yaml"
    )


@pytest.mark.prefect
async def test_submit_bundle_stitches_the_overlay_and_a_later_one_replaces_it(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    """The checkout is set to exactly the submission's overlay: the payload
    lands, is recorded, and a config-only submission from another session
    takes it off again."""
    user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(
        sdir, _bundle_text(methods=["patched"]), _specs(methods=["patched"])
    )
    _add_backend(app, db)
    workdir = project_dir(project)

    submitted = await submit_bundle(
        db,
        user=user,
        session=session,
        project=project,
        registry=app.state.backend_registry,
    )

    assert (workdir / "rules" / "patched.smk").is_file()
    assert 'include: "rules/patched.smk"' in (workdir / "Snakefile").read_text()
    record = json.loads((workdir / ".pypsa-app" / "overlay.json").read_text())
    assert record["sha"] == project.workflow_sha
    assert [f["path"] for f in record["files"]] == ["Snakefile", "rules/patched.smk"]
    manifest = read_manifest(project, session.id, 1)
    assert [f["path"] for f in manifest["overlay"]["files"]] == [
        "Snakefile",
        "rules/patched.smk",
    ]
    assert manifest["overlay"]["digest"] == submitted.submission.overlay.digest()
    assert {
        line.strip() for line in git("status", "--porcelain", cwd=workdir).splitlines()
    } == {"M Snakefile", "?? rules/"}

    # A submission cannot re-stitch under a live run.
    other = AgentSession(user_id=user.id, project_id=project.id)
    db.add(other)
    db.commit()
    other_dir = create_session_dir(project, other.id)
    _write_passing_session(other_dir, _bundle_text())
    submitted.run.status = RunStatus.RUNNING
    db.commit()
    with pytest.raises(BundleError, match="project-busy"):
        await submit_bundle(
            db,
            user=user,
            session=other,
            project=project,
            registry=app.state.backend_registry,
        )

    submitted.run.status = RunStatus.COMPLETED
    db.commit()
    await submit_bundle(
        db,
        user=user,
        session=other,
        project=project,
        registry=app.state.backend_registry,
    )

    assert not (workdir / "rules").exists()
    assert (workdir / "Snakefile").read_text() == MODEL_SNAKEFILE
    assert not (workdir / ".pypsa-app" / "overlay.json").exists()
    assert git("status", "--porcelain", cwd=workdir) == ""


@pytest.mark.prefect
async def test_submit_bundle_refuses_to_revert_a_hand_edited_stitched_file(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(
        sdir, _bundle_text(methods=["patched"]), _specs(methods=["patched"])
    )
    _add_backend(app, db)
    submitted = await submit_bundle(
        db,
        user=user,
        session=session,
        project=project,
        registry=app.state.backend_registry,
    )
    submitted.run.status = RunStatus.FAILED
    db.commit()
    workdir = project_dir(project)
    (workdir / "rules" / "patched.smk").write_text("rule patched:\n    shell: 'x'\n")

    other = AgentSession(user_id=user.id, project_id=project.id)
    db.add(other)
    db.commit()
    _write_passing_session(create_session_dir(project, other.id), _bundle_text())

    with pytest.raises(BundleError, match="overlay-tree-modified"):
        await submit_bundle(
            db,
            user=user,
            session=other,
            project=project,
            registry=app.state.backend_registry,
        )
    assert (workdir / "rules" / "patched.smk").read_text().endswith("'x'\n")


@pytest.mark.prefect
def test_route_submits_and_returns_the_one_run(
    client: TestClient, db: Session, tmp_path: Path, pixi: None
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    token, session = _mint_turn(db, user, project)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())
    _add_backend(client.app, db)

    r = client.post(
        f"{AGENT_PREFIX}/bundle/submit",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 201, r.text
    body = r.json()
    assert body["submission"] == 1
    assert body["model"] == MODEL
    assert body["name"] == "bundle-s1"
    assert body["run_names"] == ["study"]
    assert body["manifest_path"] == "runs/1/manifest.json"
    assert body["configfile"] == f".pypsa-app/sessions/{session.id}/runs/1/config.yaml"
    assert body["scenarios_file"] == (
        f".pypsa-app/sessions/{session.id}/runs/1/scenarios.yaml"
    )
    assert RENDERED_TARGET in body["targets"]
    assert body["shared_resources"]["policy"] == "base"
    assert uuid.UUID(body["run_id"])
    assert body["ref"] == f':run{{id="{body["run_id"]}"}}'


def test_preview_route_reports_the_gate_and_the_fold(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    token, session = _mint_turn(db, user, project)
    sdir = create_session_dir(project, session.id)
    headers = {"Authorization": f"Bearer {token}"}
    _write_passing_session(sdir, _bundle_text(changes=[LEVER]))

    failing = client.get(f"{AGENT_PREFIX}/bundle/preview", headers=headers)

    assert failing.status_code == 200, failing.text
    assert failing.json()["passed"] is False
    assert "frame-missing" in [f["code"] for f in failing.json()["findings"]]
    assert failing.json()["config_text"] is None

    _write_passing_session(sdir, _bundle_text())

    passing = client.get(f"{AGENT_PREFIX}/bundle/preview", headers=headers)

    assert passing.status_code == 200, passing.text
    body = passing.json()
    assert body["passed"] is True
    assert body["submission"] == 1
    assert body["run_names"] == ["study"]
    assert yaml.safe_load(body["config_text"])["run"]["name"] == ["study"]
    assert body["scenarios_text"] == "study: {}\n"
    assert RENDERED_TARGET in body["targets"]
    assert body["verify"]["study"][0]["stage"] == "prepared"
    assert body["shared_resources"]["policy"] == "base"
    assert body["snakemake_args"][: len(FLAGS)] == FLAGS
    assert not (sdir / "runs").exists()


def test_preview_route_lists_the_overlay_files(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _provisioned_project(db, user, repo)
    token, session = _mint_turn(db, user, project)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(
        sdir, _bundle_text(methods=["patched"]), _specs(methods=["patched"])
    )

    r = client.get(
        f"{AGENT_PREFIX}/bundle/preview", headers={"Authorization": f"Bearer {token}"}
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["passed"] is True
    assert body["overlay_files"] == [
        {"path": "Snakefile", "mode": "modified", "origin": "methods/patched/payload"},
        {
            "path": "rules/patched.smk",
            "mode": "added",
            "origin": "methods/patched/payload",
        },
    ]
    assert git("status", "--porcelain", cwd=project_dir(project)) == ""


def test_preview_route_without_a_bundle_is_422(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    token, session = _mint_turn(db, user, project)
    _write_passing_session(create_session_dir(project, session.id))

    r = client.get(
        f"{AGENT_PREFIX}/bundle/preview",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422, r.text


def test_route_no_bundle_yet_is_422(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    token, session = _mint_turn(db, user, project)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir)
    _add_backend(client.app, db)

    r = client.post(
        f"{AGENT_PREFIX}/bundle/submit",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422, r.text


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
    key: BundleRunKey = STUDY,
    status: RunStatus = RunStatus.COMPLETED,
) -> Run:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id if project is not None else None,
        agent_session_id=session_id,
        workflow="dummy",
        configfile=submission_file_relpath(session_id, key.submission, "config.yaml"),
        kind="bundle",
        status=status,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def _fail_job(db: Session, run: Run, *, scenario: str, rule: str) -> None:
    """The workflow's own report of a failed job, with its {run} wildcard."""
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule=rule,
            wildcards={"run": scenario, "horizon": "2040"},
            status=RunJobStatus.FAILED,
        )
    )
    db.commit()
    db.refresh(run)


def _write_manifest(
    project: Project,
    session_id: uuid.UUID,
    run: Run,
    *,
    verify: list[dict],
    key: BundleRunKey = STUDY,
    scenarios: dict[str, list[dict]] | None = None,
) -> None:
    """A v4 manifest: `verify` is the one `study` scenario's unless
    `scenarios` maps names to their verify lists."""
    per_scenario = scenarios if scenarios is not None else {"study": verify}
    manifest = {
        "version": 4,
        "run_id": str(run.id),
        "submission": key.submission,
        "model": MODEL,
        "methods": [],
        "bundle_sha256": "test",
        "configfile": run.configfile,
        "scenarios_file": submission_file_relpath(
            session_id, key.submission, "scenarios.yaml"
        ),
        "run_names": list(per_scenario),
        "shared_resources": {
            "policy": "base",
            "exclude": ["costs_"],
            "reason": "test",
            "unshared_keys": [],
        },
        "targets": [],
        "scenarios": [
            {
                "name": name,
                "verify": entries,
                "verdict": None,
                "findings": [],
                "network_path": None,
            }
            for name, entries in per_scenario.items()
        ],
        "created": "2026-01-01T00:00:00+00:00",
        "verdict": None,
        "findings": [],
        "failed_scenarios": [],
        "settled_at": None,
    }
    path = submission_dir(project, session_id, key.submission)
    (path / "manifest.json").write_text(json.dumps(manifest))


def _place_network(project: Project, relpath: str) -> None:
    dest = project_dir(project) / relpath
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURE_NETWORK, dest)


def test_settle_bundle_run_pass_updates_manifest_and_resume_prompt(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Verifying at the prepared stage gives a clean pass, since the solved
    # stage for this fixture also carries a failing and a raising assert.
    user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/prepared.nc")
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        run,
        verify=[{"stage": "prepared", "path": "results/networks/prepared.nc"}],
    )

    text = settle_bundle_run(db, run).text

    assert "Bundle verdict: pass (submission 1)" in text
    assert "Scenarios: study pass (results/networks/prepared.nc)" in text
    assert "Manifest: runs/1/manifest.json (session artifact)" in text

    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "pass"
    codes = [f["code"] for f in manifest["findings"]]
    assert "assert-pass" in codes
    assert manifest["settled_at"]
    assert manifest["failed_scenarios"] == []
    study = manifest["scenarios"][0]
    assert study["verdict"] == "pass"
    assert study["network_path"] == "results/networks/prepared.nc"
    assert "assert-pass" in [f["code"] for f in study["findings"]]

    calls: list[object] = []
    monkeypatch.setattr(app.state.turns, "start", lambda spec: calls.append(spec))

    delivery = _fired_run_delivery(db, session, run)
    asyncio.run(start_resume_turn(delivery, app.state.turns))

    db.refresh(session)
    prompt_text = session.messages[0].parts["parts"][0]["text"]
    assert "Bundle verdict: pass" in prompt_text
    assert "Manifest: runs/1/manifest.json (session artifact)" in prompt_text
    assert len(calls) == 1


def test_settle_bundle_run_reports_every_scenario(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/reference/networks/prepared.nc")
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        run,
        verify=[],
        scenarios={
            "reference": [
                {"stage": "prepared", "path": "results/reference/networks/prepared.nc"}
            ],
            "tight": [
                {"stage": "prepared", "path": "results/tight/networks/prepared.nc"}
            ],
        },
    )

    text = settle_bundle_run(db, run).text

    assert text.startswith("Bundle verdict: fail (submission 1)\n")
    assert "[FAIL] no-network: tight: no verify network exists in the workdir" in text
    assert (
        "Scenarios: reference pass (results/reference/networks/prepared.nc); "
        "tight fail (no-network)"
    ) in text
    # The workflow itself reported no failed job.
    assert "Failed scenario" not in text
    manifest = read_manifest(project, session.id, 1)
    assert [
        (s["name"], s["verdict"], s["network_path"]) for s in manifest["scenarios"]
    ] == [
        ("reference", "pass", "results/reference/networks/prepared.nc"),
        ("tight", "fail", None),
    ]
    assert latest_settled_submission(db, session.id) == 1
    assert oracle_run_ids(db, session.id) == [str(run.id)]
    status = bundle_run_submission(db, run)
    assert status is not None
    assert status.verdict == "fail"
    assert status.model == MODEL
    assert [(s.name, s.verdict, s.network_path) for s in status.scenarios] == [
        ("reference", "pass", "results/reference/networks/prepared.nc"),
        ("tight", "fail", None),
    ]


def _clean_asserts(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fixture card's solved-stage asserts fail against the fixture
    network; these tests are about the scenario-effects check."""
    import pypsa_app.backend.services.agent.bundle as bundle_module

    monkeypatch.setattr(
        bundle_module,
        "check_network_asserts",
        lambda *_a, **_k: Verdict(checker="network-asserts"),
    )


def _two_solved_scenarios(
    db: Session, tmp_path: Path, case_changes: list[dict]
) -> tuple[Project, AgentSession, Run]:
    """A settled set of two scenarios, both verified at the solved stage on
    a copy of the fixture network, so the case is the reference's twin."""
    user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    scenarios = [
        {"name": "reference", "changes": []},
        {"name": "case", "changes": case_changes},
    ]
    (sdir / "bundle.yaml").write_text(_bundle_text(scenarios=scenarios))
    _place_network(project, "results/reference/networks/solved_2050.nc")
    _place_network(project, "results/case/networks/solved_2050.nc")
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        run,
        verify=[],
        scenarios={
            name: [
                {"stage": "solved", "path": f"results/{name}/networks/solved_2050.nc"}
            ]
            for name in ("reference", "case")
        },
    )
    return project, session, run


def test_a_scenario_solved_like_the_reference_warns_on_a_pass(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A case whose network is the reference's twin still passes, but the
    settlement says so in the resume text and in the manifest, so the
    agents report no effect instead of a result."""
    _clean_asserts(monkeypatch)
    cap = _change("co2_budget.upper", {2050: 0.2}, "specs", "emissions_target", "L0")
    project, session, run = _two_solved_scenarios(db, tmp_path, [cap])

    text = settle_bundle_run(db, run).text

    assert text.startswith("Bundle verdict: pass (submission 1)\n")
    assert "[WARN] scenario-no-effect: case: solved like the reference" in text
    assert ": reference: " not in text.split("Scenarios:")[1]
    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "pass"
    by_name = {s["name"]: s for s in manifest["scenarios"]}
    assert "scenario-no-effect" in [f["code"] for f in by_name["case"]["findings"]]
    assert "reference-scenario" in [f["code"] for f in by_name["reference"]["findings"]]
    # The fixture's cap binds, so no cap warning on either.
    assert "cap-not-binding" not in text


def test_an_adjustment_the_network_does_not_show_fails_the_scenario(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clean_asserts(monkeypatch)
    factor = _change(
        "adjustments.electricity.factor.Generator.solar.capital_cost",
        1.1,
        "generation_conversion",
        "wind",
        "L1",
    )
    project, session, run = _two_solved_scenarios(db, tmp_path, [factor])

    text = settle_bundle_run(db, run).text

    assert text.startswith("Bundle verdict: fail (submission 1)\n")
    assert "[FAIL] adjustment-not-applied: case: 1/case/0:" in text
    assert "did not land" in text
    manifest = read_manifest(project, session.id, 1)
    assert manifest["scenarios"][1]["verdict"] == "fail"


def test_a_running_submission_is_not_settled_but_reads_its_scenarios(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    _place_network(project, "results/reference/networks/prepared.nc")
    run = _bundle_run(
        db, user=user, project=project, session_id=session.id, status=RunStatus.RUNNING
    )
    _write_manifest(
        project,
        session.id,
        run,
        verify=[],
        scenarios={
            "reference": [
                {"stage": "prepared", "path": "results/reference/networks/prepared.nc"}
            ],
            "tight": [
                {"stage": "prepared", "path": "results/tight/networks/prepared.nc"}
            ],
        },
    )

    assert latest_settled_submission(db, session.id) is None
    assert oracle_run_ids(db, session.id) == []
    status = bundle_run_submission(db, run)
    assert status is not None
    assert status.verdict is None
    assert status.submission == 1
    assert status.scenarios_file == submission_file_relpath(
        session.id, 1, "scenarios.yaml"
    )
    assert status.shared_resources["policy"] == "base"
    assert [(s.name, s.verdict, s.network_path) for s in status.scenarios] == [
        ("reference", None, "results/reference/networks/prepared.nc"),
        ("tight", None, None),
    ]

    run.status = RunStatus.FAILED
    db.commit()

    assert latest_settled_submission(db, session.id) == 1
    assert oracle_run_ids(db, session.id) == [str(run.id)]


def test_settle_bundle_run_failing_assert_settles_fail(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/solved.nc")
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        run,
        verify=[{"stage": "solved", "path": "results/networks/solved.nc"}],
    )

    text = settle_bundle_run(db, run).text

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
    user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/prepared.nc")
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        run,
        verify=[
            {"stage": "solved", "path": "results/networks/solved.nc"},
            {"stage": "prepared", "path": "results/networks/prepared.nc"},
        ],
    )

    settled = settle_bundle_run(db, run)

    assert settled.settlement is not None
    assert settled.settlement.results[0].network_stage == "prepared"
    manifest = read_manifest(project, session.id, 1)
    study = manifest["scenarios"][0]
    assert study["network_stage"] == "prepared"
    findings = study["findings"]
    assert any(
        f["level"] == "warn"
        and f["code"] == "artifact-missing"
        and f["msg"] == "results/networks/solved.nc"
        for f in findings
    )
    assert any(f["code"] == "assert-pass" for f in findings)
    assert manifest["verdict"] == "pass"


def test_settle_bundle_run_no_network_at_all_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        run,
        verify=[{"stage": "solved", "path": "results/networks/solved.nc"}],
    )

    text = settle_bundle_run(db, run).text

    assert "Bundle verdict: fail" in text
    assert "no-network" in text

    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "fail"
    assert any(f["code"] == "no-network" for f in manifest["findings"])


def test_settle_bundle_run_failed_status_names_the_failed_scenario(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """With --keep-going the other scenarios finish, so a failed run is still
    checked scenario by scenario; the workflow's failed job names the one
    that broke through its {run} wildcard."""
    user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/reference/networks/prepared.nc")
    run = _bundle_run(
        db, user=user, project=project, session_id=session.id, status=RunStatus.FAILED
    )
    _fail_job(db, run, scenario="tight", rule="solve_network")
    _write_manifest(
        project,
        session.id,
        run,
        verify=[],
        scenarios={
            "reference": [
                {"stage": "prepared", "path": "results/reference/networks/prepared.nc"}
            ],
            "tight": [
                {"stage": "prepared", "path": "results/tight/networks/prepared.nc"}
            ],
        },
    )

    text = settle_bundle_run(db, run).text

    assert text.startswith("Bundle verdict: fail (submission 1)\n")
    assert (
        "[FAIL] scenario-failed: scenario 'tight' failed in rule solve_network" in text
    )
    assert "reference pass (results/reference/networks/prepared.nc)" in text
    assert "Failed scenario: tight" in text
    assert text.endswith("Manifest: runs/1/manifest.json (session artifact)")
    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "fail"
    assert manifest["failed_scenarios"] == ["tight"]
    assert manifest["scenarios"][0]["verdict"] == "pass"
    assert manifest["scenarios"][1]["verdict"] == "fail"
    assert manifest["settled_at"]


def test_settle_bundle_run_crashed_status_settles_infra_error_and_writes_manifest(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    run = _bundle_run(
        db, user=user, project=project, session_id=session.id, status=RunStatus.CRASHED
    )
    _write_manifest(project, session.id, run, verify=[])

    text = settle_bundle_run(db, run).text

    assert text.startswith("Bundle verdict: infra-error (submission 1)\n")
    assert text.endswith("Manifest: runs/1/manifest.json (session artifact)")
    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "infra-error"
    assert manifest["findings"] == []
    assert "settled_at" in manifest


def test_settle_bundle_run_missing_manifest_settles_infra_error(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """No manifest.json was ever written for this run, so read_manifest raises."""
    user, project, session = _system_session(db, tmp_path)
    run = _bundle_run(db, user=user, project=project, session_id=session.id)

    text = settle_bundle_run(db, run).text

    assert "Bundle verdict: infra-error" in text
    assert "runs/1/manifest.json" in text
    assert str(project_dir(project)) not in text


def test_settle_bundle_run_corrupt_manifest_settles_infra_error(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """Invalid bytes on disk raise UnicodeDecodeError or JSONDecodeError, which
    settlement must catch and return instead of raising."""
    user, project, session = _system_session(db, tmp_path)
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    submission_dir(project, session.id, 1).joinpath("manifest.json").write_bytes(
        b"\xff\xfe not valid json or utf-8"
    )

    text = settle_bundle_run(db, run).text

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
        configfile=submission_file_relpath(session_id, 1, "config.yaml"),
        kind="bundle",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()

    text = settle_bundle_run(db, run).text

    assert "Bundle verdict: infra-error (submission 1)" in text
    assert "runs/1/manifest.json" in text


def test_settle_bundle_run_collected_only_verify_path_does_not_fail_no_network(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    collected = project_dir(project) / "results" / "summary.csv"
    collected.parent.mkdir(parents=True, exist_ok=True)
    collected.write_text("carrier,capacity\n")
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        run,
        verify=[{"stage": "collected", "path": "results/summary.csv"}],
    )

    text = settle_bundle_run(db, run).text

    assert "no-network" not in text
    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "pass"
    assert not any(f["code"] == "no-network" for f in manifest["findings"])


def test_settle_bundle_run_extraction_runs_and_validates_outputs(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type(settings), "agent_exec_active", property(lambda _: True))
    user, project, session = _system_session(db, tmp_path)
    (Path(project.path) / "extract.py").write_text(EXTRACTION_PASS_SCRIPT)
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
        run,
        verify=[{"stage": "prepared", "path": "results/networks/prepared.nc"}],
    )

    settle_bundle_run(db, run)

    outdir = submission_dir(project, session.id, 1) / "extraction" / "study"
    assert (outdir / "result.csv").is_file()

    manifest = read_manifest(project, session.id, 1)
    codes = [f["code"] for f in manifest["findings"]]
    assert "script-ran" in codes
    assert "output" in codes


@pytest.mark.parametrize(
    ("configfile", "expected"),
    [
        (f".pypsa-app/sessions/{uuid.uuid4()}/runs/7/config.yaml", BundleRunKey(7)),
        (f".pypsa-app/sessions/{uuid.uuid4()}/runs/1/config.yaml", BundleRunKey(1)),
        ("config/test/config.validator.yaml", None),
        # The per-scenario shape of the one-run-per-scenario days.
        (f".pypsa-app/sessions/{uuid.uuid4()}/runs/1/study/config.yaml", None),
        (f".pypsa-app/sessions/{uuid.uuid4()}/runs/abc/config.yaml", None),
        (f".pypsa-app/sessions/{uuid.uuid4()}/runs/7/config.yml", None),
        (f"other/sessions/{uuid.uuid4()}/runs/7/config.yaml", None),
    ],
)
def test_bundle_run_key(configfile: str, expected: BundleRunKey | None) -> None:
    assert bundle_run_key(configfile) == expected
