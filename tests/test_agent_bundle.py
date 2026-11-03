"""submit_bundle: turning a verified bundle into one run carrying every scenario.

`gate_bundle`, `build_submission` and `preview_submission` are exercised as
pure functions over a registered project's workdir carrying fixture
artifacts. The session-level actions the agent's tools call
(`services/agent/bundle_actions`) are exercised over committed rows with a
fake `pixi` shim.
"""

import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.record import convert_to_record
from pypsa_app.backend.kernel.workdir import (
    create_session_dir,
    project_dir,
    record_dest,
    session_dir,
    submission_dir,
    submission_file_relpath,
)
from pypsa_app.backend.liveness import current_instance_id
from pypsa_app.backend.models import (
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
    utcnow,
)
from pypsa_app.backend.referee.verdict import Verdict
from pypsa_app.backend.services.agent.bundle import (
    BundleError,
    BundleRunKey,
    RunPlace,
    build_submission,
    bundle_run_key,
    bundle_run_submission,
    bundle_verdict,
    dispatch_staged,
    gate_bundle,
    latest_settled_submission,
    oracle_run_ids,
    preview_submission,
    read_manifest,
    scenario_network_names,
    scenario_solved_paths,
    settle_bundle_run,
    stage_bundle,
    submit_bundle,
)
from pypsa_app.backend.services.agent.bundle_actions import (
    preview_session_bundle,
    stage_session_bundle,
    submit_session_bundle,
)
from pypsa_app.backend.services.agent.model_profile import PROFILES, sharing_decision
from pypsa_app.backend.services.agent.monitors import Delivery, arm_monitor
from pypsa_app.backend.services.agent.resume import start_resume_turn
from tests.helpers.agent import capture_opened_turns
from tests.helpers.git import MODEL_SNAKEFILE, clone_into, git, init_repo, tree_digest
from tests.helpers.users import editor_access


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
    # Claimed the way claim_deliveries stamps it, or resume drops the turn.
    monitor.delivered_at = utcnow()
    monitor.claimed_by_instance_id = current_instance_id()
    db.commit()
    return Delivery(session_id=session.id, monitor_ids=[monitor.id])


KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
FIXTURE_NETWORK = Path(__file__).parent / "fixtures" / "networks" / "eur_mini.nc"
MODEL = "pypsa-eur"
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
    app: FastAPI, db: Session, name: str = "local", *, local: bool = True
) -> ComputeBackendRow:
    type_ = BackendType.LOCAL if local else BackendType.SLURM_SSH
    backend = ComputeBackendRow(name=name, type=type_, is_active=True)
    db.add(backend)
    db.commit()
    app.state.backend_registry.register(backend)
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
    pinned at its HEAD."""
    project = Project(name="p", path=None)
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    sha = clone_into(repo, project_dir(project))
    # The URL is metadata here (the checkout is the local clone); an
    # EUR-named one keeps the project profiled, like _registered_project.
    project.workflow_url = EUR_URL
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


def _add_session(db: Session, user: User, project: Project) -> AgentSession:
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return session


# --- gate_bundle / build_submission (pure functions) --------------------------


def _code_change(file: str, content: str = "x = 1\n") -> dict:
    return {
        "kind": "code",
        "payload": {"file": file, "content": content},
        "justified_by": {"book": "generation_conversion", "card": "wind", "rung": "L2"},
    }


def _data_change(target: str, source: str, key: str | None = None) -> dict:
    payload = {"target": target, "source": source}
    if key is not None:
        payload["key"] = key
    return {
        "kind": "data",
        "payload": payload,
        "justified_by": {"book": "generation_conversion", "card": "wind", "rung": "L3"},
    }


def _prefix(session: AgentSession, index: int = 1) -> str:
    return f"sessions/{session.id}/runs/{index}"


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


def test_gate_bundle_code_change_to_a_core_file_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """A whole-file change brings new files only; a path the checkout holds
    needs a fork change, in a registered project as in a provisioned one."""
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(
        sdir, _bundle_text(extra_changes=[_code_change("scripts/_helpers.py")])
    )

    with pytest.raises(BundleError, match="core-file-change") as exc:
        gate_bundle(project, session.id)

    assert "scripts/_helpers.py" in str(exc.value.detail)


def test_gate_bundle_code_change_stages_a_new_file(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(
        sdir, _bundle_text(extra_changes=[_code_change("scripts/x.py")])
    )

    gated = gate_bundle(project, session.id)

    assert list(gated.staging.files) == ["scripts/x.py"]
    assert gated.staging.files["scripts/x.py"].role == "script"
    assert gated.staging.files["scripts/x.py"].origin == "1/7"


def test_gate_bundle_refuses_a_rule_change_that_re_solves(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """The industry-3 steel runner's rule file: a copy of solve_network for a
    modified network is refused at the gate, naming the rule."""
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    content = (
        Path(__file__).parent / "fixtures/referee/steel_hbi_break_even.smk"
    ).read_text()
    rule = {
        "kind": "rule",
        "payload": {
            "file": "rules/steel_hbi_break_even.smk",
            "rule_name": "prepare_two_route_steel_network",
            "content": content,
        },
        "justified_by": {"book": "generation_conversion", "card": "wind", "rung": "L4"},
    }
    _write_passing_session(sdir, _bundle_text(extra_changes=[rule]))

    with pytest.raises(BundleError, match="staged-rule-solves") as exc:
        gate_bundle(project, session.id)

    assert "solve_two_route_steel_network" in str(exc.value.detail)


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
    monkeypatch.setattr(
        settings_module.Settings, "exec_active", property(lambda _: True)
    )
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
    # The harness's own run block: the scenario list, the output prefix, the
    # scenarios file, the sharing decision.
    assert overlay["run"] == {
        "name": ["study"],
        "prefix": _prefix(session),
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
    rendered = f"results/{_prefix(session)}/study/networks/solved_2040.nc"
    assert rendered in submission.targets
    assert (
        f"resources/{_prefix(session)}/study/networks/composed_2040.nc"
        in submission.targets
    )
    assert ("solved", rendered) in submission.scenarios[0].verify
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
    prefix = _prefix(session)
    assert f"results/{prefix}/reference/networks/solved_2040.nc" in reference.targets
    assert f"results/{prefix}/more-wind/networks/solved_2040.nc" in more_wind.targets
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
        # Keys only the per-scenario composition reads keep the stack shared.
        (["sector.enhanced_geothermal.enable"], "base", []),
        (["sector.enhanced_geothermal.industry_heat.enable"], "base", []),
        (["sector.industry_t.must_run", "sector.industry_t.heat500+"], "base", []),
        # The block above an exception, or a sibling a resource rule reads, does not.
        (["sector.enhanced_geothermal"], False, ["sector.enhanced_geothermal"]),
        (
            ["sector.enhanced_geothermal.lcoe_bins"],
            False,
            ["sector.enhanced_geothermal.lcoe_bins"],
        ),
        (
            ["sector.industry_t.endogenise_sectors"],
            False,
            ["sector.industry_t.endogenise_sectors"],
        ),
        (
            ["sector.enhanced_geothermal.enable", "sector.heating"],
            False,
            ["sector.heating"],
        ),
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


def test_sharing_decision_names_the_compose_only_exception() -> None:
    decision = sharing_decision(
        PROFILES["pypsa-eur"],
        ["sector.enhanced_geothermal.industry_heat.enable", "co2_budget.upper"],
    )

    assert decision.policy == "base"
    assert "sector.enhanced_geothermal.industry_heat" in decision.reason
    assert "co2_budget.upper" not in decision.reason
    assert "once and shared" in decision.reason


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
    entries: the fragment under the config, rules and scripts staged under
    the submission's own dir, never the checkout."""
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(
        sdir, _bundle_text(methods=["patched"]), _specs(methods=["patched"])
    )

    submission = build_submission(project, session.id, KNOWLEDGE_ROOT, index=1)

    assert submission.config["solving"]["options"]["load_shedding"] is True
    assert submission.config["patched_feature"] == {"enable": True}
    files = submission.staging.files
    assert list(files) == ["rules/patched.smk", "scripts/patched_helper.py"]
    assert files["rules/patched.smk"].role == "rule"
    assert files["scripts/patched_helper.py"].role == "script"
    assert files["rules/patched.smk"].origin == "methods/patched/payload"
    assert submission.staging.sha == project.workflow_sha
    reldir = f".pypsa-app/sessions/{session.id}/runs/1"
    assert submission.config["custom_rules"] == [f"{reldir}/rules/patched.smk"]
    assert submission.config["run"]["prefix"] == _prefix(session)
    # Staging writes nothing.
    assert not (project_dir(project) / "rules").exists()
    assert not (session_dir(project, session.id) / "runs" / "1" / "rules").exists()
    assert git("status", "--porcelain", cwd=project_dir(project)) == ""


def test_build_submission_leaves_a_payloads_bytecode_behind(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """A payload tree imported or run locally grows a __pycache__; the
    submission carries the source files alone."""
    knowledge = tmp_path / "knowledge"
    shutil.copytree(KNOWLEDGE_ROOT, knowledge)
    scripts = knowledge / "methods/patched/payload/pypsa-eur/new/scripts"
    (scripts / "__pycache__").mkdir()
    (scripts / "__pycache__" / "patched_helper.cpython-313.pyc").write_bytes(b"\x00")
    (scripts / "stray.pyc").write_bytes(b"\x00")
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(
        sdir, _bundle_text(methods=["patched"]), _specs(methods=["patched"])
    )

    submission = build_submission(project, session.id, knowledge, index=1)

    assert list(submission.staging.files) == [
        "rules/patched.smk",
        "scripts/patched_helper.py",
    ]


def test_build_submission_stages_a_shared_payload_once(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    methods = ["patched", "shared"]
    _write_passing_session(sdir, _bundle_text(methods=methods), _specs(methods=methods))

    submission = build_submission(project, session.id, KNOWLEDGE_ROOT, index=1)

    assert list(submission.staging.files) == [
        "rules/patched.smk",
        "scripts/patched_helper.py",
    ]
    assert len(submission.config["custom_rules"]) == 1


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
    change = _data_change("data/minmax.csv", "minmax.csv", key="solving.minmax")
    _write_passing_session(sdir, _bundle_text(extra_changes=[change]))

    with pytest.raises(BundleError, match="data-source-missing"):
        gate_bundle(project, session.id)

    (sdir / "files").mkdir()
    (sdir / "files" / "minmax.csv").write_text("country,carrier,min\nES,solar,76000\n")

    gated = gate_bundle(project, session.id)

    staged = gated.staging.files["data/minmax.csv"]
    assert staged.content.startswith("country,")
    assert (staged.role, staged.origin) == ("data", "session file")


def test_data_change_key_lands_in_the_folded_config(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    change = _data_change("data/minmax.csv", "minmax.csv", key="solving.minmax")
    _write_passing_session(sdir, _bundle_text(extra_changes=[change]))
    (sdir / "files").mkdir()
    (sdir / "files" / "minmax.csv").write_text("country,min\nES,1\n")

    submission = build_submission(project, session.id, KNOWLEDGE_ROOT, index=1)

    reldir = f".pypsa-app/sessions/{session.id}/runs/1"
    assert submission.config["solving"]["minmax"] == f"{reldir}/data/minmax.csv"
    assert submission.config["custom_rules"] == []


def test_a_data_change_can_point_the_solve_hook_at_a_staged_file(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """The sanctioned channel for a constraint on the optimisation: a new hook
    file staged by a data change whose key is the workflow's own
    `solving.options.custom_extra_functionality`, never a staged solve rule."""
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    change = _data_change(
        "hooks/no_gas_dri.py",
        "no_gas_dri.py",
        key="solving.options.custom_extra_functionality",
    )
    _write_passing_session(sdir, _bundle_text(extra_changes=[change]))
    (sdir / "files").mkdir()
    (sdir / "files" / "no_gas_dri.py").write_text(
        "def no_gas_dri(n, snapshots, snakemake):\n    pass\n"
    )

    submission = build_submission(project, session.id, KNOWLEDGE_ROOT, index=1)

    reldir = f".pypsa-app/sessions/{session.id}/runs/1"
    assert submission.config["solving"]["options"]["custom_extra_functionality"] == (
        f"{reldir}/hooks/no_gas_dri.py"
    )
    assert submission.staging.files["hooks/no_gas_dri.py"].role == "data"


CONSTRAINT_HOOK = """\
import linopy


def cap_egs(n, snapshots, snakemake):
    egs = n.links.index[n.links.carrier == "geothermal heat"]
    p_nom = n.model["Link-p_nom"].loc[egs]
    n.model.add_constraints(p_nom.sum() <= 5000, name="egs_cap")
"""

ADDING_HOOK = """\
def cap_egs(n, snapshots, snakemake):
    n.add("Link", "EGS industry heat", bus0="DE geothermal", bus1="DE industry")
    n.links.loc["EGS industry heat", "p_nom_extendable"] = True
    n.madd("Bus", ["DE industry heat"])
"""


def _hook_verdict(content: str, target: str = "hooks/cap_egs.py") -> Verdict:
    from pypsa_app.backend.services.agent.staging import check_hook

    verdict = Verdict(checker="staging")
    check_hook("1/7", target, content, verdict)
    return verdict


def _codes(verdict: Verdict, level: str) -> list[str]:
    return [f.code for f in verdict.findings if f.level == level]


def test_check_hook_passes_a_hook_that_only_constrains_the_model() -> None:
    verdict = _hook_verdict(CONSTRAINT_HOOK)

    assert not verdict.failed
    assert _codes(verdict, "pass") == ["hook-shape", "hook-adds-components"]


@pytest.mark.parametrize(
    "content",
    [
        "def cap_egs(n, snapshots, snakemake)\n    pass\n",  # does not parse
        "def other(n, snapshots, snakemake):\n    pass\n",  # not the stem
        "def cap_egs(n):\n    pass\n",  # one positional parameter
        "class cap_egs:\n    pass\n",  # not a function
    ],
)
def test_check_hook_fails_the_shape_the_solve_cannot_call(content: str) -> None:
    verdict = _hook_verdict(content)

    assert _codes(verdict, "fail") == ["hook-shape"]
    assert "cap_egs" in verdict.fail_lines()


def test_check_hook_takes_a_trailing_default_or_varargs() -> None:
    default = _hook_verdict(
        "def cap_egs(n, snapshots, snakemake, limit=5000):\n    pass\n"
    )
    varargs = _hook_verdict("def cap_egs(*args):\n    pass\n")

    assert not default.failed
    assert not varargs.failed


def test_check_hook_fails_a_hook_that_adds_components() -> None:
    """The 2026-10-30 bundle's hook: the model is built before the hook runs,
    so an added link or bus is a model feature, not a constraint."""
    verdict = _hook_verdict(ADDING_HOOK)

    assert _codes(verdict, "fail") == ["hook-adds-components"]
    [msg] = [f.msg for f in verdict.findings if f.code == "hook-adds-components"]
    assert "n.add() at line 2" in msg
    assert "a store to n.links at line 3" in msg
    assert "n.madd() at line 4" in msg
    assert "cite the card's L2+ variant as an open finding" in msg


def test_check_hook_reads_the_network_by_the_hooks_own_parameter_name() -> None:
    renamed = _hook_verdict(
        "def cap_egs(network, snapshots, snakemake):\n"
        "    network.import_components_from_dataframe(df, 'Link')\n"
        "    network.generators = network.generators.drop('x')\n"
    )
    local = _hook_verdict(
        "def cap_egs(n, snapshots, snakemake):\n"
        "    m = n.copy()\n"
        "    m.add('Load', 'probe', bus='x')\n"
    )
    helper = _hook_verdict(
        "def _path(n):\n"
        "    n.add('Link', 'EGS industry heat', bus0='a', bus1='b')\n\n"
        "def cap_egs(n, snapshots, snakemake):\n"
        "    _path(n)\n"
    )

    assert _codes(renamed, "fail") == ["hook-adds-components"]
    assert "network.import_components_from_dataframe()" in renamed.fail_lines()
    assert "a store to network.generators" in renamed.fail_lines()
    # A copy is not the network the solve builds its model from.
    assert not local.failed
    # A helper the hook calls adds just the same.
    assert _codes(helper, "fail") == ["hook-adds-components"]


def test_gate_bundle_refuses_a_hook_that_adds_an_energy_path(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    change = _data_change(
        "hooks/cap_egs.py",
        "cap_egs.py",
        key="solving.options.custom_extra_functionality",
    )
    _write_passing_session(sdir, _bundle_text(extra_changes=[change]))
    (sdir / "files").mkdir()
    (sdir / "files" / "cap_egs.py").write_text(ADDING_HOOK)

    with pytest.raises(BundleError, match="hook-adds-components"):
        gate_bundle(project, session.id)

    (sdir / "files" / "cap_egs.py").write_text(CONSTRAINT_HOOK)

    gated = gate_bundle(project, session.id)

    assert gated.staging.files["hooks/cap_egs.py"].content == CONSTRAINT_HOOK


# The bundle the runner composed on 2026-10-30 for "a drilling breakthrough
# letting geothermal heat supply industrial process heat up to 200 °C": a
# staged Linopy hook that tried to add the energy path, and a capital-cost
# adjustment on `enhanced geothermal`, a link-name fragment, not a carrier.
# Both failed only after the solve; the gate now refuses both.
_GEOTHERMAL_CONFIG = {
    **_DEFAULT_CONFIG,
    "sector": {
        "enhanced_geothermal": {"enable": False, "industry_heat": {"enable": False}}
    },
    "adjustments": {"sector": {"factor": {"Link": {}}}},
}
_GEOTHERMAL_CONSUMERS = _CONSUMERS + (
    'egs = cfg["sector"]["enhanced_geothermal"]["enable"]\n'
    'ih = cfg["sector"]["enhanced_geothermal"]["industry_heat"]["enable"]\n'
    'adj = cfg["adjustments"]["sector"]["factor"]["Link"]\n'
    'factor = adj[carrier]["capital_cost"]\n'
)
# `adjustments.<block>.<mode>.<Component>.<carrier>.<attribute>: number`,
# typed like the fork's own schema.
_NUMBER_LEAVES = {"type": "object", "additionalProperties": {"type": "number"}}
_GEOTHERMAL_SCHEMA = {
    **_DEFAULT_SCHEMA,
    "properties": {
        **_DEFAULT_SCHEMA["properties"],
        "adjustments": {
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "additionalProperties": {
                    "type": "object",
                    "additionalProperties": {
                        "type": "object",
                        "additionalProperties": _NUMBER_LEAVES,
                    },
                },
            },
        },
    },
}
_PLOTTING = yaml.safe_dump(
    {
        "plotting": {
            "nice_names": {"geothermal heat": "Geothermal heat"},
            "tech_colors": {
                "geothermal heat": "#ba91b1",
                "geothermal organic rankine cycle": "#ffbf00",
                "geothermal industry heat": "#c46a8a",
            },
        }
    }
)
IMPROVISED_HOOK = """\
def geothermal_industry_heat(n, snapshots, snakemake):
    surface = n.buses.index[n.buses.carrier == "geothermal heat"]
    n.add("Link", surface + " industry", bus0=surface, bus1="DE heat100-200 industry")
    lhs = n.model["Link-p"].loc[:, surface]
    n.model.add_constraints(lhs >= 0, name="geothermal_industry_heat")
"""


def _geothermal_project(db: Session, tmp_path: Path) -> tuple[Project, AgentSession]:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = init_repo(
        tmp_path / "repo",
        {
            "Snakefile": MODEL_SNAKEFILE,
            "config/config.default.yaml": yaml.safe_dump(_GEOTHERMAL_CONFIG),
            "config/schema.default.json": json.dumps(_GEOTHERMAL_SCHEMA),
            "config/plotting.default.yaml": _PLOTTING,
            "scripts/build_renewable_profiles.py": (
                "cap = cfg['renewable']['onwind']['capacity_per_sqkm']\n"
            ),
            "scripts/_helpers.py": _GEOTHERMAL_CONSUMERS,
        },
    )
    project = _provisioned_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return project, session


def _geothermal_scenarios(carrier: str, *, switch: bool) -> list[dict]:
    breakthrough = [
        _change(
            "sector.enhanced_geothermal.enable",
            value=True,
            book="generation_conversion",
            card="wind",
        ),
        _change(
            f"adjustments.sector.factor.Link.{carrier}.capital_cost",
            0.5,
            "generation_conversion",
            "wind",
        ),
    ]
    if switch:
        breakthrough.insert(
            1,
            _change(
                "sector.enhanced_geothermal.industry_heat.enable",
                value=True,
                book="generation_conversion",
                card="wind",
            ),
        )
    return [
        {"name": "carbon-price-120", "changes": []},
        {"name": "geothermal-breakthrough", "changes": breakthrough},
    ]


_GEOTHERMAL_SPECS = _specs(
    scenarios=[
        {"name": "carbon-price-120", "varies": "the completed case"},
        {"name": "geothermal-breakthrough", "varies": "geothermal heat for industry"},
    ]
)


def test_gate_refuses_the_improvised_geothermal_industry_heat_bundle(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, session = _geothermal_project(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    hook = _data_change(
        "hooks/geothermal_industry_heat.py",
        "geothermal_industry_heat.py",
        key="solving.options.custom_extra_functionality",
    )
    hook["justified_by"]["rung"] = "L2"
    (sdir / "files").mkdir()
    (sdir / "files" / "geothermal_industry_heat.py").write_text(IMPROVISED_HOOK)
    _write_passing_session(
        sdir,
        _bundle_text(
            extra_changes=[hook],
            scenarios=_geothermal_scenarios("enhanced geothermal", switch=False),
        ),
        _GEOTHERMAL_SPECS,
    )

    with pytest.raises(BundleError) as refused:
        gate_bundle(project, session.id)

    message = str(refused.value)
    assert "hook-adds-components" in message
    assert "adjustment-carrier" in message
    assert "'enhanced geothermal'" in message
    assert "geothermal heat" in message
    assert "kind-rung-mismatch" not in message


def test_the_config_only_geothermal_industry_heat_bundle_passes_shared(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, session = _geothermal_project(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(
        sdir,
        _bundle_text(scenarios=_geothermal_scenarios("geothermal heat", switch=True)),
        _GEOTHERMAL_SPECS,
    )

    submission = build_submission(project, session.id, KNOWLEDGE_ROOT, index=2)

    assert submission.sharing.policy == "base"
    assert yaml.safe_load(submission.scenarios_text)["geothermal-breakthrough"] == {
        "sector": {
            "enhanced_geothermal": {"enable": True, "industry_heat": {"enable": True}}
        },
        "adjustments": {
            "sector": {"factor": {"Link": {"geothermal heat": {"capital_cost": 0.5}}}}
        },
    }


def test_gate_bundle_keyless_data_change_needs_a_rule_reading_it(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    (sdir / "files").mkdir()
    (sdir / "files" / "t.csv").write_text("a,b\n")
    change = _data_change("data/t.csv", "t.csv")
    _write_passing_session(sdir, _bundle_text(extra_changes=[change]))

    with pytest.raises(BundleError, match="data-key-missing"):
        gate_bundle(project, session.id)

    # A staged rule that names the target path reads it: accepted.
    rule = {
        "kind": "rule",
        "payload": {
            "file": "rules/reads_t.smk",
            "rule_name": "reads_t",
            "content": 'rule reads_t:\n    input:\n        "data/t.csv",\n',
        },
        "justified_by": {"book": "generation_conversion", "card": "wind", "rung": "L4"},
    }
    _write_passing_session(sdir, _bundle_text(extra_changes=[rule, change]))

    gated = gate_bundle(project, session.id)

    assert gated.staging.rule_files == ("rules/reads_t.smk",)
    assert gated.staging.data_keys == ()


def test_build_submission_prefixes_targets_and_verify_paths(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())

    submission = build_submission(project, session.id, KNOWLEDGE_ROOT, index=3)

    prefix = _prefix(session, 3)
    assert f"results/{prefix}/study/networks/solved_2040.nc" in submission.targets
    assert f"resources/{prefix}/study/networks/composed_2040.nc" in submission.targets
    assert (
        "solved",
        f"results/{prefix}/study/networks/solved_2040.nc",
    ) in submission.scenarios[0].verify
    assert all(
        p.startswith(("results/sessions", "resources/sessions"))
        for p in submission.targets
    )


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

    assert f"results/{_prefix(session)}/extra_5.nc" in submission.targets


# --- submit_bundle / route ----------------------------------------------------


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
        access=editor_access(project, user),
        session=session,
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
    prefix = _prefix(session)
    assert f"results/{prefix}/reference/networks/solved_2040.nc" in args
    assert f"results/{prefix}/tight/networks/solved_2040.nc" in args
    # No pypsa-app.yaml in the fixture repo, so no declared pull to extend
    # with the verify paths: the run pulls the backend's default.
    assert run.pull is None
    assert run.keep == []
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
    assert manifest["version"] == 5
    assert manifest["staged"] == {
        "sha": "",
        "digest": submission.staging.digest(),
        "files": [],
    }
    assert manifest["run_id"] == str(run.id)
    assert manifest["run_names"] == ["reference", "tight"]
    assert manifest["shared_resources"]["policy"] == "base"
    assert [s["name"] for s in manifest["scenarios"]] == ["reference", "tight"]
    assert {
        "stage": "solved",
        "path": f"results/{prefix}/tight/networks/solved_2040.nc",
    } in (manifest["scenarios"][1]["verify"])
    assert manifest["verdict"] is None
    assert submitted.manifest_path == "runs/1/manifest.json"
    assert sorted(p.name for p in submission_dir(project, session.id, 1).iterdir()) == [
        "config.yaml",
        "manifest.json",
        "scenarios.yaml",
    ]

    second = await submit_bundle(
        db,
        access=editor_access(project, user),
        session=session,
        registry=app.state.backend_registry,
    )
    assert second.submission.index == 2
    assert second.run.configfile == (
        f".pypsa-app/sessions/{session.id}/runs/2/config.yaml"
    )


async def test_submit_bundle_pull_is_the_files_pull_plus_anchored_verify_paths(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session = _system_session(db, tmp_path)
    (project_dir(project) / "pypsa-app.yaml").write_text(
        "pull: [logs/**]\nkeep: [/resources/]\n"
    )
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())
    _add_backend(app, db)

    submitted = await submit_bundle(
        db,
        access=editor_access(project, user),
        session=session,
        registry=app.state.backend_registry,
    )

    run = submitted.run
    verify = [
        e["path"]
        for scenario in read_manifest(project, session.id, 1)["scenarios"]
        for e in scenario["verify"]
    ]
    assert verify
    assert run.pull == ["logs/**", *dict.fromkeys(f"/{p}" for p in verify)]
    assert run.keep == ["/resources/"]


def _stage(app: FastAPI, db: Session, user: User, session: AgentSession):
    return stage_bundle(
        db,
        access=editor_access(session.project, user),
        session=session,
        registry=app.state.backend_registry,
    )


def test_stage_bundle_materializes_the_submission_without_a_run(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """The agent's first step: the fold lands in its own dir, the manifest
    carries no run, and nothing is dispatched."""
    user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())
    _add_backend(app, db)

    staged = _stage(app, db, user, session)

    assert staged.submission.index == 1
    assert staged.manifest_path == "runs/1/manifest.json"
    run_dir = submission_dir(project, session.id, 1)
    assert (run_dir / "config.yaml").read_text() == staged.submission.config_text
    assert (run_dir / "scenarios.yaml").is_file()
    manifest = read_manifest(project, session.id, 1)
    assert manifest["run_id"] is None
    assert manifest["bundle_sha256"] == staged.bundle_sha
    assert db.scalars(select(Run)).all() == []


async def test_dispatch_staged_runs_the_staged_submission(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())
    _add_backend(app, db)
    staged = _stage(app, db, user, session)

    submitted = await submit_bundle(
        db,
        access=editor_access(project, user),
        session=session,
        registry=app.state.backend_registry,
        submission=staged.submission.index,
    )

    assert submitted.submission.index == 1
    assert submitted.run.configfile == staged.submission.configfile
    assert read_manifest(project, session.id, 1)["run_id"] == str(submitted.run.id)
    # The next one-step submit takes the next index, not the dispatched one.
    assert bundle_run_key(submitted.run.configfile or "") == BundleRunKey(1)


async def test_dispatch_staged_refuses_a_bundle_edited_since_staging(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())
    _add_backend(app, db)
    staged = _stage(app, db, user, session)
    (sdir / "bundle.yaml").write_text(
        _bundle_text().replace("problem: test bundle", "problem: another question")
    )

    with pytest.raises(BundleError, match="stale-submission"):
        await dispatch_staged(
            db,
            access=editor_access(project, user),
            session=session,
            registry=app.state.backend_registry,
            submission=staged.submission.index,
        )

    assert db.scalars(select(Run)).all() == []


async def test_dispatch_staged_refuses_an_unstaged_or_dispatched_index(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())
    _add_backend(app, db)

    async def dispatch(index: int):
        return await dispatch_staged(
            db,
            access=editor_access(project, user),
            session=session,
            registry=app.state.backend_registry,
            submission=index,
        )

    with pytest.raises(BundleError, match="never staged"):
        await dispatch(1)

    _stage(app, db, user, session)
    manifest = read_manifest(project, session.id, 1)
    manifest["run_id"] = str(uuid.uuid4())
    (submission_dir(project, session.id, 1) / "manifest.json").write_text(
        json.dumps(manifest)
    )
    with pytest.raises(BundleError, match="already dispatched"):
        await dispatch(1)


def test_stage_session_bundle_returns_the_fold_and_no_run(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = _add_session(db, user, project)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())
    _add_backend(app, db)

    body = stage_session_bundle(
        db,
        editor_access(project, user),
        session,
        app.state.backend_registry,
        backend=None,
    ).model_dump(mode="json")

    assert body["submission"] == 1
    assert body["configfile"] == f".pypsa-app/sessions/{session.id}/runs/1/config.yaml"
    assert body["snakemake_args"][: len(FLAGS)] == FLAGS
    assert (
        f"results/{_prefix(session)}/study/networks/solved_2040.nc" in body["targets"]
    )
    assert len(body["bundle_sha256"]) == 64
    assert "run_id" not in body
    assert read_manifest(project, session.id, 1)["run_id"] is None


async def _submit(app: FastAPI, db: Session, user: User, session: AgentSession):
    return await submit_bundle(
        db,
        access=editor_access(session.project, user),
        session=session,
        registry=app.state.backend_registry,
    )


def _new_session(db: Session, user: User, project: Project) -> AgentSession:
    other = AgentSession(user_id=user.id, project_id=project.id)
    db.add(other)
    db.commit()
    return other


async def test_submit_bundle_stages_files_in_its_own_dir_and_leaves_the_checkout(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(
        sdir, _bundle_text(methods=["patched"]), _specs(methods=["patched"])
    )
    _add_backend(app, db)
    workdir = project_dir(project)
    before = tree_digest(workdir, skip=(".pypsa-app",))

    submitted = await _submit(app, db, user, session)

    run_dir = submission_dir(project, session.id, 1)
    assert (run_dir / "rules" / "patched.smk").is_file()
    assert (run_dir / "scripts" / "patched_helper.py").is_file()
    cfg = yaml.safe_load((workdir / submitted.run.configfile).read_text())
    reldir = f".pypsa-app/sessions/{session.id}/runs/1"
    assert cfg["patched_feature"] == {"enable": True}
    assert cfg["custom_rules"] == [f"{reldir}/rules/patched.smk"]
    assert cfg["run"]["prefix"] == _prefix(session)
    manifest = read_manifest(project, session.id, 1)
    assert manifest["version"] == 5
    assert [(f["path"], f["role"]) for f in manifest["staged"]["files"]] == [
        ("rules/patched.smk", "rule"),
        ("scripts/patched_helper.py", "script"),
    ]
    assert manifest["staged"]["digest"] == submitted.submission.staging.digest()
    assert manifest["staged"]["sha"] == project.workflow_sha
    # The checkout is untouched: clean and byte-identical.
    assert git("status", "--porcelain", cwd=workdir) == ""
    assert tree_digest(workdir, skip=(".pypsa-app",)) == before
    assert not (workdir / "rules").exists()
    assert not (workdir / ".pypsa-app" / "overlay.json").exists()


async def test_second_submission_in_a_session_is_self_contained(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session = _provisioned_session(db, tmp_path)
    _write_passing_session(
        create_session_dir(project, session.id),
        _bundle_text(methods=["patched"]),
        _specs(methods=["patched"]),
    )
    _add_backend(app, db)
    first = await _submit(app, db, user, session)
    first.run.status = RunStatus.RUNNING
    db.commit()

    second = await _submit(app, db, user, session)

    # A live run no longer blocks a submission: it dispatches and waits.
    assert second.run.status == RunStatus.QUEUED
    assert second.submission.index == 2
    second_dir = submission_dir(project, session.id, 2)
    first_dir = submission_dir(project, session.id, 1)
    assert (first_dir / "rules" / "patched.smk").is_file()
    config_text = second_dir.joinpath("config.yaml").read_text()
    assert "runs/1" not in config_text
    assert "runs/2" in config_text


async def test_registered_project_submits_a_payload_bundle(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session = _system_session(db, tmp_path)
    _write_passing_session(
        create_session_dir(project, session.id),
        _bundle_text(methods=["patched"]),
        _specs(methods=["patched"]),
    )
    _add_backend(app, db)
    workdir = project_dir(project)
    before = tree_digest(workdir, skip=(".pypsa-app",))

    submitted = await _submit(app, db, user, session)

    assert (submission_dir(project, session.id, 1) / "rules" / "patched.smk").is_file()
    assert submitted.run.kind == "bundle"
    assert tree_digest(workdir, skip=(".pypsa-app",)) == before


async def test_submit_session_bundle_returns_the_one_run_and_arms_a_monitor(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = _add_session(db, user, project)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())
    _add_backend(app, db)

    body = (
        await submit_session_bundle(
            db,
            editor_access(project, user),
            session,
            app.state.backend_registry,
            backend=None,
            submission=None,
        )
    ).model_dump(mode="json")

    assert body["submission"] == 1
    assert body["model"] == MODEL
    assert body["name"] == "bundle-s1"
    assert body["run_names"] == ["study"]
    assert body["manifest_path"] == "runs/1/manifest.json"
    assert body["configfile"] == f".pypsa-app/sessions/{session.id}/runs/1/config.yaml"
    assert body["scenarios_file"] == (
        f".pypsa-app/sessions/{session.id}/runs/1/scenarios.yaml"
    )
    assert (
        f"results/{_prefix(session)}/study/networks/solved_2040.nc" in body["targets"]
    )
    assert body["shared_resources"]["policy"] == "base"
    assert uuid.UUID(body["run_id"])
    assert body["ref"] == f':run{{id="{body["run_id"]}"}}'
    with new_session() as fresh:
        monitor = fresh.get(AgentMonitor, uuid.UUID(body["monitor_id"]))
        assert monitor is not None
        assert monitor.session_id == session.id
        assert monitor.subject_id == uuid.UUID(body["run_id"])
        assert monitor.kind == MonitorKind.RUN
        assert monitor.name == "bundle-s1"
        assert monitor.state == MonitorState.ARMED


def _preview(project: Project, user: User, session: AgentSession) -> dict[str, Any]:
    return preview_session_bundle(editor_access(project, user), session).model_dump(
        mode="json"
    )


def test_preview_session_bundle_reports_the_gate_and_the_fold(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = _add_session(db, user, project)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text(changes=[LEVER]))

    failing = _preview(project, user, session)

    assert failing["passed"] is False
    assert "frame-missing" in [f["code"] for f in failing["findings"]]
    assert failing["config_text"] is None

    _write_passing_session(sdir, _bundle_text())

    body = _preview(project, user, session)

    assert body["passed"] is True
    assert body["submission"] == 1
    assert body["run_names"] == ["study"]
    assert yaml.safe_load(body["config_text"])["run"]["name"] == ["study"]
    assert body["scenarios_text"] == "study: {}\n"
    assert (
        f"results/{_prefix(session)}/study/networks/solved_2040.nc" in body["targets"]
    )
    assert body["verify"]["study"][0]["stage"] == "prepared"
    assert body["shared_resources"]["policy"] == "base"
    assert body["snakemake_args"][: len(FLAGS)] == FLAGS
    assert not (sdir / "runs").exists()


def test_preview_session_bundle_lists_the_staged_files_and_writes_nothing(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _provisioned_project(db, user, repo)
    session = _add_session(db, user, project)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(
        sdir, _bundle_text(methods=["patched"]), _specs(methods=["patched"])
    )

    body = _preview(project, user, session)

    assert body["passed"] is True
    assert body["staged_files"] == [
        {
            "path": "rules/patched.smk",
            "role": "rule",
            "origin": "methods/patched/payload",
        },
        {
            "path": "scripts/patched_helper.py",
            "role": "script",
            "origin": "methods/patched/payload",
        },
    ]
    assert git("status", "--porcelain", cwd=project_dir(project)) == ""
    assert not (sdir / "runs").exists()


def test_preview_session_bundle_without_a_bundle_is_422(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = _add_session(db, user, project)
    _write_passing_session(create_session_dir(project, session.id))

    with pytest.raises(DomainError) as exc_info:
        _preview(project, user, session)

    assert exc_info.value.status_code == 422


async def test_submit_session_bundle_with_no_bundle_yet_is_422(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    session = _add_session(db, user, project)
    sdir = create_session_dir(project, session.id)
    _write_passing_session(sdir)
    _add_backend(app, db)

    with pytest.raises(DomainError) as exc_info:
        await submit_session_bundle(
            db,
            editor_access(project, user),
            session,
            app.state.backend_registry,
            backend=None,
            submission=None,
        )

    assert exc_info.value.status_code == 422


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


def _fail_job(
    db: Session,
    run: Run,
    *,
    scenario: str,
    rule: str,
    cause_class: RunJobCauseClass | None = None,
    cause: str | None = None,
) -> None:
    """The workflow's own report of a failed job, with its {run} wildcard."""
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule=rule,
            wildcards={"run": scenario, "horizon": "2040"},
            status=RunJobStatus.FAILED,
            cause_class=cause_class,
            cause=cause,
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

    calls = capture_opened_turns(monkeypatch)

    delivery = _fired_run_delivery(db, session, run)
    start_resume_turn(delivery)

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


@pytest.mark.parametrize("verdict", ["pass", "fail", "infra-error", "transient"])
def test_bundle_verdict_reads_the_header_line(verdict: str) -> None:
    text = f"Bundle verdict: {verdict} (submission 2)\nCause: boom"

    assert bundle_verdict(text) == verdict


@pytest.mark.parametrize("text", ["", "Run finished", "Bundle verdict: bogus\nx"])
def test_bundle_verdict_is_none_for_foreign_text(text: str) -> None:
    assert bundle_verdict(text) is None


def _failed_study_run(
    db: Session,
    tmp_path: Path,
    cause_class: RunJobCauseClass | None,
    cause: str | None,
) -> tuple[Run, Project, AgentSession]:
    user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    run = _bundle_run(
        db, user=user, project=project, session_id=session.id, status=RunStatus.FAILED
    )
    _fail_job(
        db,
        run,
        scenario="study",
        rule="solve_network",
        cause_class=cause_class,
        cause=cause,
    )
    _write_manifest(
        project,
        session.id,
        run,
        verify=[{"stage": "solved", "path": "results/study/networks/solved.nc"}],
    )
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
    run, project, session = _failed_study_run(
        db, tmp_path, cause_class, "HTTP 503 from the data server"
    )

    text = settle_bundle_run(db, run).text

    assert text.startswith(
        f"Bundle verdict: {verdict} (submission 1)\n"
        "Cause: HTTP 503 from the data server\n"
    )
    assert bundle_verdict(text) == verdict
    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == verdict
    finding = next(f for f in manifest["findings"] if f["code"] == cause_class.value)
    assert finding["level"] == "warn"
    assert "HTTP 503 from the data server" in finding["msg"]


def test_settle_bundle_run_transient_without_a_cause_text_still_names_one(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    run, _project, _session = _failed_study_run(
        db, tmp_path, RunJobCauseClass.EXTERNAL_TRANSIENT, None
    )

    text = settle_bundle_run(db, run).text

    assert "Cause: solve_network failed: external-transient\n" in text


@pytest.mark.parametrize("cause_class", [RunJobCauseClass.RESOURCE_KILL, None])
def test_settle_bundle_run_other_failed_job_causes_settle_fail(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    cause_class: RunJobCauseClass | None,
) -> None:
    run, _project, _session = _failed_study_run(db, tmp_path, cause_class, "oom")

    text = settle_bundle_run(db, run).text

    assert text.startswith("Bundle verdict: fail (submission 1)\n")
    assert "Cause:" not in text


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


def test_settle_bundle_run_unconverted_network_fails_network_missing(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/prepared.nc", convert=False)
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        run,
        verify=[{"stage": "prepared", "path": "results/networks/prepared.nc"}],
    )

    settle_bundle_run(db, run)

    manifest = read_manifest(project, session.id, 1)
    assert manifest["verdict"] == "fail"
    assert any(
        f["code"] == "network-missing"
        and f["msg"].endswith("the network has no current record")
        for f in manifest["findings"]
    )


def test_settle_bundle_run_stale_record_fails_network_missing(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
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


def test_scenario_network_names_label_each_scenarios_solved_network(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """The conversion lists a scenario's solved network under the scenario's
    name. Two solved paths with one file name are one network twice over
    (a method's own variant, listed first, and the base solve it builds on):
    the first is the scenario's, the other stays unnamed."""
    user, project, session = _system_session(db, tmp_path)
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        run,
        verify=[],
        scenarios={
            "hourly-90": [
                {"stage": "prepared", "path": "resources/h90/networks/composed.nc"},
                {"stage": "solved", "path": "results/h90/cfe/solved.nc"},
                {"stage": "solved", "path": "results/h90/networks/solved.nc"},
            ],
            "no-matching": [{"stage": "collected", "path": "results/nm/summary.csv"}],
        },
    )

    assert scenario_solved_paths(db, run) == {
        "hourly-90": ["results/h90/cfe/solved.nc"]
    }
    assert scenario_network_names(db, run) == {"results/h90/cfe/solved.nc": "hourly-90"}

    run.kind = "workflow"
    assert scenario_network_names(db, run) == {}


def test_a_pathways_horizons_are_named_after_their_files(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """One scenario with several solved networks (planning horizons) names
    each after its file; with a second scenario, after the scenario and the
    year, so two pathways' horizons never share a name."""
    user, project, session = _system_session(db, tmp_path)
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    horizons = [
        {"stage": "solved", "path": "results/study/networks/solved_2030.nc"},
        {"stage": "solved", "path": "results/study/networks/solved_2040.nc"},
    ]
    _write_manifest(project, session.id, run, verify=horizons)

    assert scenario_network_names(db, run) == {
        "results/study/networks/solved_2030.nc": "solved_2030",
        "results/study/networks/solved_2040.nc": "solved_2040",
    }

    _write_manifest(
        project,
        session.id,
        run,
        verify=[],
        scenarios={
            "study": horizons,
            "high-gas": [
                {"stage": "solved", "path": "results/hg/networks/solved_2030.nc"},
                {"stage": "solved", "path": "results/hg/networks/solved_2040.nc"},
            ],
            "reference": [{"stage": "solved", "path": "results/ref/solved.nc"}],
        },
    )

    assert scenario_network_names(db, run) == {
        "results/study/networks/solved_2030.nc": "study 2030",
        "results/study/networks/solved_2040.nc": "study 2040",
        "results/hg/networks/solved_2030.nc": "high-gas 2030",
        "results/hg/networks/solved_2040.nc": "high-gas 2040",
        "results/ref/solved.nc": "reference",
    }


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
    monkeypatch.setattr(
        settings_module.Settings, "exec_active", property(lambda _: True)
    )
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


# Fixed, not uuid4(): xdist workers must collect identical test ids.
_SESSION_ID = "4c19e684-951b-46d0-8832-9393ce8ccf59"


@pytest.mark.parametrize(
    ("configfile", "expected"),
    [
        (f".pypsa-app/sessions/{_SESSION_ID}/runs/7/config.yaml", BundleRunKey(7)),
        (f".pypsa-app/sessions/{_SESSION_ID}/runs/1/config.yaml", BundleRunKey(1)),
        ("config/test/config.validator.yaml", None),
        # The per-scenario shape of the one-run-per-scenario days.
        (f".pypsa-app/sessions/{_SESSION_ID}/runs/1/study/config.yaml", None),
        (f".pypsa-app/sessions/{_SESSION_ID}/runs/abc/config.yaml", None),
        (f".pypsa-app/sessions/{_SESSION_ID}/runs/7/config.yml", None),
        (f"other/sessions/{_SESSION_ID}/runs/7/config.yaml", None),
    ],
)
def test_bundle_run_key(configfile: str, expected: BundleRunKey | None) -> None:
    assert bundle_run_key(configfile) == expected


# --- reserved names and harness keys -------------------------------------------


@pytest.mark.parametrize("name", ["config.yaml", "scenarios.yaml", "manifest.json"])
def test_gate_bundle_refuses_staged_files_named_like_the_submissions_own(
    app: FastAPI, db: Session, tmp_path: Path, name: str
) -> None:
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    (sdir / "files").mkdir()
    (sdir / "files" / "x.txt").write_text("a: 1\n")
    for change in (
        _code_change(name),
        _data_change(name, "x.txt", key="solving.minmax"),
    ):
        _write_passing_session(sdir, _bundle_text(extra_changes=[change]))

        with pytest.raises(BundleError, match="staged-path-refused") as exc:
            gate_bundle(project, session.id)

        assert name in str(exc.value.detail)


def test_gate_bundle_refuses_a_config_change_to_custom_rules(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    change = _change("custom_rules", ["/abs/x.smk"], "generation_conversion", "wind")
    _write_passing_session(sdir, _bundle_text(extra_changes=[change]))

    with pytest.raises(BundleError, match="run-key-reserved"):
        gate_bundle(project, session.id)


@pytest.mark.parametrize("key", ["run.prefix", "custom_rules"])
def test_gate_bundle_refuses_a_data_key_on_a_harness_key(
    app: FastAPI, db: Session, tmp_path: Path, key: str
) -> None:
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    (sdir / "files").mkdir()
    (sdir / "files" / "x.csv").write_text("a,b\n")
    change = _data_change("data/x.csv", "x.csv", key=key)
    _write_passing_session(sdir, _bundle_text(extra_changes=[change]))

    with pytest.raises(BundleError, match="run-key-reserved"):
        gate_bundle(project, session.id)


def test_gate_bundle_fails_when_a_data_file_takes_a_staged_rule_path(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    (sdir / "files").mkdir()
    (sdir / "files" / "x.csv").write_text("a,b\n")
    change = _data_change("rules/patched.smk", "x.csv", key="solving.minmax")
    methods = ["patched"]
    _write_passing_session(
        sdir,
        _bundle_text(methods=methods, extra_changes=[change]),
        _specs(methods=methods),
    )

    with pytest.raises(BundleError, match="staged-path-refused") as exc:
        gate_bundle(project, session.id)

    assert "rules/patched.smk" in str(exc.value.detail)


def test_gate_bundle_refuses_two_different_data_files_on_one_target(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _provisioned_session(db, tmp_path)
    sdir = create_session_dir(project, session.id)
    (sdir / "files").mkdir()
    (sdir / "files" / "a.csv").write_text("a,b\n")
    (sdir / "files" / "b.csv").write_text("c,d\n")
    changes = [
        _data_change("data/x.csv", "a.csv", key="solving.minmax"),
        _data_change("data/x.csv", "b.csv", key="solving.minmax"),
    ]
    _write_passing_session(sdir, _bundle_text(extra_changes=changes))

    with pytest.raises(BundleError, match="staged-path-refused") as exc:
        gate_bundle(project, session.id)

    assert "data/x.csv" in str(exc.value.detail)


def test_stage_submission_fails_on_an_unparsable_payload_fragment(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    from pypsa_app.backend.referee.bundle import check_bundle
    from pypsa_app.backend.services.agent.staging import stage_submission

    _user, project, session = _provisioned_session(db, tmp_path)
    root = tmp_path / "knowledge"
    shutil.copytree(KNOWLEDGE_ROOT, root)
    (root / "methods/patched/payload/pypsa-eur/config.yaml").write_text(
        "a: [unclosed\n"
    )
    bundle, _verdict = check_bundle(_bundle_text(methods=["patched"]))
    assert bundle is not None

    _staging, verdict = stage_submission(project, session.id, bundle, root)

    fails = [f for f in verdict.findings if f.code == "payload-missing"]
    assert len(fails) == 1
    assert "methods/patched/payload config.yaml" in fails[0].msg
    assert str(tmp_path) not in fails[0].msg
