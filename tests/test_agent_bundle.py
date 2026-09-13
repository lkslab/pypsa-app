"""submit_bundle: turning a verified bundle into one dispatched run per scenario.

`gate_bundle`/`build_run_specs` are exercised as pure functions over a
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
from typing import Any

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    UserRole,
    Visibility,
)
from pypsa_app.backend.referee.report import report_scaffold
from pypsa_app.backend.services.agent.bundle import (
    SUBMISSION_NAME,
    BundleError,
    BundleRunKey,
    build_run_specs,
    bundle_run_key,
    bundle_run_network,
    gate_bundle,
    latest_settled_submission,
    oracle_run_ids,
    read_manifest,
    settle_bundle_run,
    submit_bundle,
)
from pypsa_app.backend.services.agent.resume import start_resume_turn
from pypsa_app.backend.services.backend_registry import LOCAL_BACKEND_URL
from pypsa_app.backend.services.project_workdir import (
    ensure_session_dir,
    project_dir,
    scenario_run_dir,
    scenario_run_reldir,
    submission_dir,
)
from pypsa_app.backend.settings import API_V1_PREFIX, settings
from pypsa_app.backend.utils.agent_token import mint_turn_token

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
FIXTURE_NETWORK = Path(__file__).parent / "fixtures" / "networks" / "eur_mini.nc"
MODEL = "pypsa-eur"
# What the profile renders the study's solved network target to.
RENDERED_TARGET = "results/study/networks/solved_2040.nc"
STUDY = BundleRunKey(submission=1, scenario="study")

GOOD_TRACKER = """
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


def _tracker(**extra: Any) -> str:
    doc = yaml.safe_load(GOOD_TRACKER)
    for key, value in extra.items():
        doc["keys"][key] = {"value": value, "why": f"{key} agreed"}
    return yaml.safe_dump(doc)


def _change(key: str, value: Any, book: str, card: str, rung: str = "L1") -> dict:
    return {
        "kind": "config",
        "payload": {"key": key, "value": value},
        "justified_by": {"book": book, "card": card, "rung": rung},
    }


def _frame(key: str, value: Any, tracker_key: str) -> dict:
    return _change(key, value, "tracker", tracker_key, "L0")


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


def _filled_bullets(anchor: str, n: int, prefix: str) -> str:
    bullets = "\n".join(f"- {prefix} agreement {i}" for i in range(n))
    return f"{anchor}\n{bullets}\n"


def _passing_report() -> str:
    """A report.md with zero fails at the pre-bundle stage."""
    text = report_scaffold(title="Battery sizing for GB 2035")
    for anchor, n, prefix in (
        ("<!-- z:problem-statement -->", 3, "problem"),
        ("<!-- z:modelling-ansatz -->", 4, "ansatz"),
        ("<!-- z:policy-context -->", 3, "policy"),
    ):
        text = text.replace(f"{anchor}\n", _filled_bullets(anchor, n, prefix))
    return text


def _write_passing_session(
    sdir: Path, bundle_text: str | None = None, tracker_text: str = GOOD_TRACKER
) -> None:
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "report.md").write_text(_passing_report())
    (sdir / "tracker.yaml").write_text(tracker_text)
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
_DEFAULT_SCHEMA = {
    "properties": {
        "clustering": {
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
            }
        }
    }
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
        yaml.safe_dump(_DEFAULT_CONFIG)
    )
    (repo / "config" / "schema.default.json").write_text(json.dumps(_DEFAULT_SCHEMA))
    (repo / "scripts").mkdir()
    (repo / "scripts" / "build_renewable_profiles.py").write_text(
        "cap = cfg['renewable']['onwind']['capacity_per_sqkm']\n"
    )
    (repo / "scripts" / "_helpers.py").write_text(_CONSUMERS)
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


def add_user(db: Session, role: UserRole = UserRole.USER) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role)
    db.add(user)
    db.commit()
    return user


def _add_backend(
    db: Session, name: str = "local", url: str = LOCAL_BACKEND_URL
) -> SnakedispatchBackend:
    backend = SnakedispatchBackend(name=name, url=url, is_active=True)
    db.add(backend)
    db.commit()
    return backend


def _registered_project(db: Session, user: User, repo: Path) -> Project:
    project = Project(
        user_id=user.id, name="p", visibility=Visibility.PRIVATE, path=str(repo)
    )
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


def _mint_turn(
    db: Session, user: User, project: Project | None
) -> tuple[str, AgentSession]:
    session = AgentSession(
        user_id=user.id, project_id=project.id if project is not None else None
    )
    db.add(session)
    db.flush()
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return mint_turn_token(user.id, turn.id), session


# --- gate_bundle / build_run_specs (pure functions) --------------------------


def test_gate_bundle_passes_with_the_frame_in_the_bundle(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())

    gated = gate_bundle(project, session.id)

    assert gated.bundle.problem == "test bundle"
    assert gated.tracker["spatial_resolution"] == 5


def test_gate_bundle_missing_bundle_yaml_raises_artifact_error(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    from pypsa_app.backend.services.agent.artifacts import ArtifactError

    _user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
    _write_passing_session(sdir)

    with pytest.raises(ArtifactError):
        gate_bundle(project, session.id)


def test_gate_bundle_code_change_fails_kind_not_executable(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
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

    with pytest.raises(BundleError, match="kind-not-executable"):
        gate_bundle(project, session.id)


def test_gate_bundle_frame_missing_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """Every settled frame key must land in the bundle; a lever alone fails."""
    _user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text(changes=[LEVER]))

    with pytest.raises(BundleError, match="frame-missing"):
        gate_bundle(project, session.id)


def test_gate_bundle_frame_disagreeing_with_tracker_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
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
    sdir = ensure_session_dir(project, session.id)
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
    sdir = ensure_session_dir(project, session.id)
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


def test_gate_bundle_ignores_the_report(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """report.md is the report writer's deliverable, never a bundle gate."""
    _user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())
    (sdir / "report.md").unlink()

    gated = gate_bundle(project, session.id)

    assert gated.bundle is not None


def test_gate_bundle_failing_tracker_gate_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())
    doc = yaml.safe_load(GOOD_TRACKER)
    del doc["keys"]["extraction"]
    (sdir / "tracker.yaml").write_text(yaml.safe_dump(doc))

    with pytest.raises(BundleError, match="key-missing"):
        gate_bundle(project, session.id)


def test_build_run_specs_folds_one_study_config_and_renders_targets(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())

    submission = build_run_specs(project, session.id, KNOWLEDGE_ROOT)

    assert [spec.scenario for spec in submission.specs] == ["study"]
    spec = submission.specs[0]
    overlay = yaml.safe_load(spec.config_text)
    assert overlay["run"]["name"] == "study"
    assert overlay["renewable"]["onwind"]["capacity_per_sqkm"] == 4.0
    assert overlay["clustering"]["temporal"]["averaging"] == "168h"
    assert overlay["countries"] == ["DE"]
    # The profile's deployment overlay sits underneath the study.
    assert overlay["solving"]["solver"]["name"] == "highs"
    assert RENDERED_TARGET in spec.targets
    assert "resources/study/networks/composed_2040.nc" in spec.targets
    assert ("solved", RENDERED_TARGET) in spec.verify


def test_build_run_specs_one_config_per_scenario(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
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
        _tracker(
            scenarios=[
                {"name": "reference", "varies": "reference case"},
                {"name": "more-wind", "varies": "more-wind case"},
            ]
        ),
    )

    submission = build_run_specs(project, session.id, KNOWLEDGE_ROOT)

    assert [spec.scenario for spec in submission.specs] == ["reference", "more-wind"]
    reference, more_wind = submission.specs
    assert yaml.safe_load(reference.config_text)["run"]["name"] == "reference"
    assert yaml.safe_load(reference.config_text)["renewable"]["onwind"] == {
        "capacity_per_sqkm": 4.0
    }
    assert yaml.safe_load(more_wind.config_text)["renewable"]["onwind"] == {
        "capacity_per_sqkm": 6.0
    }
    assert "results/reference/networks/solved_2040.nc" in reference.targets
    assert "results/more-wind/networks/solved_2040.nc" in more_wind.targets


def test_gate_bundle_scenarios_disagreeing_with_tracker_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
    scenarios = [{"name": "reference", "changes": []}, {"name": "b", "changes": []}]
    _write_passing_session(sdir, _bundle_text(scenarios=scenarios))

    with pytest.raises(BundleError, match="scenarios-mismatch"):
        gate_bundle(project, session.id)


def test_build_run_specs_folds_method_entries_under_the_bundle(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
    _write_passing_session(
        sdir,
        _bundle_text(methods=["load-shedding"]),
        _tracker(methods=["load-shedding"]),
    )

    submission = build_run_specs(project, session.id, KNOWLEDGE_ROOT)

    overlay = yaml.safe_load(submission.specs[0].config_text)
    assert overlay["solving"]["options"]["load_shedding"] is True
    assert submission.methods == ["load-shedding"]


def test_gate_bundle_method_needing_a_payload_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
    _write_passing_session(
        sdir, _bundle_text(methods=["patched"]), _tracker(methods=["patched"])
    )

    with pytest.raises(BundleError, match="method-not-executable"):
        gate_bundle(project, session.id)


def test_build_run_specs_renders_invocation_extra_targets(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
    invocation = {
        "extra_targets": ["results/extra_{clustering.cluster_network.n_clusters}.nc"]
    }
    _write_passing_session(sdir, _bundle_text(invocation=invocation))

    submission = build_run_specs(project, session.id, KNOWLEDGE_ROOT)

    assert "results/extra_5.nc" in submission.specs[0].targets


# --- submit_bundle / route ----------------------------------------------------


@pytest.mark.prefect
async def test_submit_bundle_dispatches_one_run_per_scenario(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
    scenarios = [{"name": "reference", "changes": []}, {"name": "tight", "changes": []}]
    _write_passing_session(
        sdir,
        _bundle_text(scenarios=scenarios),
        _tracker(
            scenarios=[
                {"name": "reference", "varies": "reference case"},
                {"name": "tight", "varies": "tight case"},
            ]
        ),
    )
    _add_backend(db)

    runs, index = await submit_bundle(db, user=user, session=session, project=project)

    assert index == 1
    assert [bundle_run_key(r.configfile or "").scenario for r in runs] == [
        "reference",
        "tight",
    ]
    for run in runs:
        assert run.kind == "bundle"
        assert run.agent_session_id == session.id
    reference = runs[0]
    assert reference.configfile == (
        f".pypsa-app/sessions/{session.id}/runs/1/reference/config.yaml"
    )
    assert "results/reference/networks/solved_2040.nc" in (
        reference.snakemake_args or []
    )
    # Local execution needs a core count; the profile's flags ride along.
    assert (reference.snakemake_args or [])[:4] == [
        "--workflow-profile",
        "none",
        "--cores",
        "1",
    ]
    cfg = yaml.safe_load((project_dir(project) / reference.configfile).read_text())
    assert cfg["run"]["name"] == "reference"

    manifest = read_manifest(project, session.id, BundleRunKey(1, "tight"))
    assert manifest["version"] == 2
    assert manifest["run_id"] == str(runs[1].id)
    assert manifest["scenario"] == "tight"
    assert manifest["scenarios"] == ["reference", "tight"]
    assert {"stage": "solved", "path": "results/tight/networks/solved_2040.nc"} in (
        manifest["verify"]
    )
    record = json.loads(
        (submission_dir(project, session.id, 1) / SUBMISSION_NAME).read_text()
    )
    assert [s["name"] for s in record["scenarios"]] == ["reference", "tight"]

    second_runs, second_index = await submit_bundle(
        db, user=user, session=session, project=project
    )
    assert second_index == 2
    assert second_runs[0].configfile.startswith(
        f".pypsa-app/sessions/{session.id}/runs/2/"
    )


async def test_submit_bundle_on_hpc_backend_raises(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    _add_backend(db, name="remote", url="http://remote.invalid")

    with pytest.raises(DomainError, match="local backend"):
        await submit_bundle(db, user=user, session=session, project=project)


@pytest.mark.prefect
def test_route_submits_and_returns_one_entry_per_run(
    client: TestClient, db: Session, tmp_path: Path, pixi: None
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    token, session = _mint_turn(db, user, project)
    sdir = ensure_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())
    _add_backend(db)

    r = client.post(
        f"{AGENT_PREFIX}/bundle/submit",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 201, r.text
    body = r.json()
    assert body["submission"] == 1
    assert body["model"] == MODEL
    assert len(body["runs"]) == 1
    run = body["runs"][0]
    assert run["name"] == "bundle-s1-study"
    assert run["scenario"] == "study"
    assert run["manifest_path"] == "runs/1/study/manifest.json"
    assert RENDERED_TARGET in run["targets"]


def test_route_no_bundle_yet_is_422(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    project = _registered_project(db, user, repo)
    token, session = _mint_turn(db, user, project)
    sdir = ensure_session_dir(project, session.id)
    _write_passing_session(sdir)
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
    sdir = ensure_session_dir(project, session.id)
    _write_passing_session(sdir, _bundle_text())
    _add_backend(db, name="remote", url="http://remote.invalid")

    r = client.post(
        f"{AGENT_PREFIX}/bundle/submit",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422, r.text
    assert "local backend" in r.json()["detail"]


def test_route_without_project_is_409(client: TestClient, db: Session) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session = _mint_turn(db, user, None)

    r = client.post(
        f"{AGENT_PREFIX}/bundle/submit",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 409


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
        user_id=user.id,
        project_id=project.id if project is not None else None,
        agent_session_id=session_id,
        workflow="dummy",
        configfile=f"{scenario_run_reldir(session_id, key.submission, key.scenario)}"
        "/config.yaml",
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
    run: Run,
    *,
    verify: list[dict],
    key: BundleRunKey = STUDY,
    scenarios: list[str] | None = None,
) -> None:
    manifest = {
        "version": 2,
        "run_id": str(run.id),
        "submission": key.submission,
        "scenario": key.scenario,
        "scenarios": scenarios or [key.scenario],
        "model": MODEL,
        "methods": [],
        "bundle_sha256": "test",
        "configfile": run.configfile,
        "targets": [],
        "verify": verify,
        "created": "2026-01-01T00:00:00+00:00",
    }
    path = scenario_run_dir(project, session_id, key.submission, key.scenario)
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
    sdir = ensure_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/prepared.nc")
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        run,
        verify=[{"stage": "prepared", "path": "results/networks/prepared.nc"}],
    )

    text = settle_bundle_run(db, run)

    assert "Bundle verdict: pass" in text
    assert "Scenario: study (submission 1, scenario 1 of 1)" in text
    assert "Scenarios: study COMPLETED (pass)" in text
    assert "Submission complete: yes" in text
    assert "Manifest: runs/1/study/manifest.json (session artifact)" in text

    manifest = read_manifest(project, session.id, STUDY)
    assert manifest["verdict"] == "pass"
    codes = [f["code"] for f in manifest["findings"]]
    assert "assert-pass" in codes
    assert "settled_at" in manifest

    calls: list[dict] = []
    monkeypatch.setattr(app.state.turns, "start", lambda **kw: calls.append(kw))

    asyncio.run(start_resume_turn(run.id, app.state.backend_registry, app.state.turns))

    db.refresh(session)
    prompt_text = session.messages[0].parts["parts"][0]["text"]
    assert "Bundle verdict: pass" in prompt_text
    assert "Manifest: runs/1/study/manifest.json (session artifact)" in prompt_text
    assert len(calls) == 1


def test_settle_bundle_run_reports_its_siblings(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/prepared.nc")
    reference = BundleRunKey(1, "reference")
    tight = BundleRunKey(1, "tight")
    first = _bundle_run(
        db, user=user, project=project, session_id=session.id, key=reference
    )
    second = _bundle_run(
        db,
        user=user,
        project=project,
        session_id=session.id,
        key=tight,
        status=RunStatus.RUNNING,
    )
    for run, key in ((first, reference), (second, tight)):
        _write_manifest(
            project,
            session.id,
            run,
            verify=[{"stage": "prepared", "path": "results/networks/prepared.nc"}],
            key=key,
            scenarios=["reference", "tight"],
        )

    text = settle_bundle_run(db, first)

    assert "Scenario: reference (submission 1, scenario 1 of 2)" in text
    assert "Scenarios: reference COMPLETED (pass); tight RUNNING" in text
    assert "Submission complete: no (1 of 2 settled)" in text
    assert latest_settled_submission(db, session.id) is None
    assert oracle_run_ids(db, session.id) == []

    second.status = RunStatus.FAILED
    db.commit()

    assert latest_settled_submission(db, session.id) == 1
    assert oracle_run_ids(db, session.id) == [str(first.id), str(second.id)]
    network = bundle_run_network(db, first)
    assert network is not None
    assert network.scenario == "reference"
    assert [s.scenario for s in network.siblings] == ["reference", "tight"]
    assert network.siblings[1].status == "FAILED"


def test_settle_bundle_run_failing_assert_settles_fail(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    _place_network(project, "results/networks/solved.nc")
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        run,
        verify=[{"stage": "solved", "path": "results/networks/solved.nc"}],
    )

    text = settle_bundle_run(db, run)

    assert "Bundle verdict: fail" in text
    assert "offshore DC wind generators should appear" in text

    manifest = read_manifest(project, session.id, STUDY)
    assert manifest["verdict"] == "fail"
    codes = [f["code"] for f in manifest["findings"]]
    assert "assert-failed" in codes
    assert "assert-error" in codes


def test_settle_bundle_run_missing_solved_falls_back_to_prepared(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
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

    settle_bundle_run(db, run)

    manifest = read_manifest(project, session.id, STUDY)
    findings = manifest["findings"]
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
    sdir = ensure_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(
        project,
        session.id,
        run,
        verify=[{"stage": "solved", "path": "results/networks/solved.nc"}],
    )

    text = settle_bundle_run(db, run)

    assert "Bundle verdict: fail" in text
    assert "no-network" in text

    manifest = read_manifest(project, session.id, STUDY)
    assert manifest["verdict"] == "fail"
    assert any(f["code"] == "no-network" for f in manifest["findings"])


def test_settle_bundle_run_failed_status_settles_fail_and_writes_manifest(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    run = _bundle_run(
        db, user=user, project=project, session_id=session.id, status=RunStatus.FAILED
    )
    _write_manifest(project, session.id, run, verify=[])

    text = settle_bundle_run(db, run)

    assert text == (
        "Bundle verdict: fail\n"
        "Scenario: study (submission 1, scenario 1 of 1)\n"
        "Scenarios: study FAILED (fail)\n"
        "Submission complete: yes\n"
        "Manifest: runs/1/study/manifest.json (session artifact)"
    )
    manifest = read_manifest(project, session.id, STUDY)
    assert manifest["verdict"] == "fail"
    assert manifest["findings"] == []
    assert "settled_at" in manifest


def test_settle_bundle_run_crashed_status_settles_infra_error_and_writes_manifest(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    run = _bundle_run(
        db, user=user, project=project, session_id=session.id, status=RunStatus.CRASHED
    )
    _write_manifest(project, session.id, run, verify=[])

    text = settle_bundle_run(db, run)

    assert text.startswith("Bundle verdict: infra-error\n")
    assert text.endswith("Manifest: runs/1/study/manifest.json (session artifact)")
    manifest = read_manifest(project, session.id, STUDY)
    assert manifest["verdict"] == "infra-error"
    assert manifest["findings"] == []
    assert "settled_at" in manifest


def test_settle_bundle_run_missing_manifest_settles_infra_error(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """No manifest.json was ever written for this run, so read_manifest raises."""
    user, project, session = _system_session(db, tmp_path)
    run = _bundle_run(db, user=user, project=project, session_id=session.id)

    text = settle_bundle_run(db, run)

    assert "Bundle verdict: infra-error" in text
    assert "runs/1/study/manifest.json" in text
    assert str(project_dir(project)) not in text


def test_settle_bundle_run_corrupt_manifest_settles_infra_error(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """Invalid bytes on disk raise UnicodeDecodeError or JSONDecodeError, which
    settlement must catch and return instead of raising."""
    user, project, session = _system_session(db, tmp_path)
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    scenario_run_dir(project, session.id, 1, "study").joinpath(
        "manifest.json"
    ).write_bytes(b"\xff\xfe not valid json or utf-8")

    text = settle_bundle_run(db, run)

    assert "Bundle verdict: infra-error" in text
    assert "runs/1/study/manifest.json" in text


def test_settle_bundle_run_project_gone_settles_infra_error(
    app: FastAPI, db: Session
) -> None:
    """A run whose project id no longer resolves, since SQLite does not
    enforce SET NULL on deletion."""
    user = add_user(db)
    session_id = uuid.uuid4()
    run = Run(
        id=uuid.uuid4(),
        user_id=user.id,
        project_id=uuid.uuid4(),
        agent_session_id=session_id,
        workflow="dummy",
        configfile=f"{scenario_run_reldir(session_id, 1, 'study')}/config.yaml",
        kind="bundle",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()

    text = settle_bundle_run(db, run)

    assert "Bundle verdict: infra-error" in text
    assert "Scenario: study (submission 1)" in text
    assert "runs/1/study/manifest.json" in text


def test_settle_bundle_run_collected_only_verify_path_does_not_fail_no_network(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user, project, session = _system_session(db, tmp_path)
    sdir = ensure_session_dir(project, session.id)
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

    text = settle_bundle_run(db, run)

    assert "no-network" not in text
    manifest = read_manifest(project, session.id, STUDY)
    assert manifest["verdict"] == "pass"
    assert not any(f["code"] == "no-network" for f in manifest["findings"])


def test_settle_bundle_run_extraction_runs_and_validates_outputs(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type(settings), "agent_exec_active", property(lambda _: True))
    user, project, session = _system_session(db, tmp_path)
    (Path(project.path) / "extract.py").write_text(EXTRACTION_PASS_SCRIPT)
    sdir = ensure_session_dir(project, session.id)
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

    outdir = scenario_run_dir(project, session.id, 1, "study") / "extraction"
    assert (outdir / "result.csv").is_file()

    manifest = read_manifest(project, session.id, STUDY)
    codes = [f["code"] for f in manifest["findings"]]
    assert "script-ran" in codes
    assert "output" in codes


@pytest.mark.parametrize(
    ("configfile", "expected"),
    [
        (
            f".pypsa-app/sessions/{uuid.uuid4()}/runs/7/tight-cap/config.yaml",
            BundleRunKey(7, "tight-cap"),
        ),
        (
            f".pypsa-app/sessions/{uuid.uuid4()}/runs/1/study/config.yaml",
            BundleRunKey(1, "study"),
        ),
        ("config/test/config.validator.yaml", None),
        (f".pypsa-app/sessions/{uuid.uuid4()}/runs/1/config.yaml", None),
        (f".pypsa-app/sessions/{uuid.uuid4()}/runs/abc/study/config.yaml", None),
        (f".pypsa-app/sessions/{uuid.uuid4()}/runs/7/study/config.yml", None),
        (f"other/sessions/{uuid.uuid4()}/runs/7/study/config.yaml", None),
    ],
)
def test_bundle_run_key(configfile: str, expected: BundleRunKey | None) -> None:
    assert bundle_run_key(configfile) == expected
