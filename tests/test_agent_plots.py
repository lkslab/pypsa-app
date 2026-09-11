"""Render-service HTTP seam: a real card render from a project workdir.

Uses the fixture knowledge base and the minted-turn-token pattern. The QA
plot fixture network stands in for a scenario run's solved network, copied
to the path that run's manifest names.
"""

import json
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import pypsa_app.backend.process.command as process_command
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Project,
    Run,
    RunStatus,
    User,
    UserRole,
    Visibility,
)
from pypsa_app.backend.services.project_workdir import (
    project_dir,
    scenario_run_dir,
    scenario_run_reldir,
    session_dir,
)
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.utils.agent_token import mint_turn_token

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
QA_NETWORK = (
    Path(__file__).parent
    / "fixtures"
    / "plots"
    / "results"
    / "baseline"
    / "networks"
    / "eur_mini.nc"
)
MODEL = "pypsa-eur"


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


def _materialize_config_default(root: Path) -> None:
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "config" / "config.default.yaml").write_text(
        yaml.safe_dump({"run": {"name": ""}})
    )


def _new_project(db: Session, user: User) -> Project:
    """A provisioned project with a materialized workdir."""
    project = Project(user_id=user.id, name="p", visibility=Visibility.PRIVATE)
    db.add(project)
    db.commit()
    db.refresh(project)
    root = project_dir(project)
    (root / ".git").mkdir(parents=True)
    _materialize_config_default(root)
    return project


def _mint_turn(db: Session, user: User, project: Project) -> tuple[str, AgentSession]:
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.flush()
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return mint_turn_token(user.id, turn.id), session


def _solved_path(scenario: str) -> str:
    return f"results/{scenario}/networks/solved_2050.nc"


def _bundle_run(
    db: Session,
    project: Project,
    session: AgentSession,
    *,
    scenario: str = "study",
    submission: int = 1,
    status: RunStatus = RunStatus.COMPLETED,
    place_network: bool = True,
) -> Run:
    """One scenario run of the session with its manifest, and its network on
    disk unless `place_network` is False."""
    configfile = f"{scenario_run_reldir(session.id, submission, scenario)}/config.yaml"
    run = Run(
        id=uuid.uuid4(),
        user_id=project.user_id,
        project_id=project.id,
        agent_session_id=session.id,
        workflow="https://example.invalid/wf",
        configfile=configfile,
        kind="bundle",
        status=status,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    manifest = {
        "version": 2,
        "run_id": str(run.id),
        "submission": submission,
        "scenario": scenario,
        "scenarios": [scenario],
        "model": MODEL,
        "methods": [],
        "bundle_sha256": "test",
        "configfile": configfile,
        "targets": [_solved_path(scenario)],
        "verify": [{"stage": "solved", "path": _solved_path(scenario)}],
        "created": "2026-01-01T00:00:00+00:00",
    }
    run_dir = scenario_run_dir(project, session.id, submission, scenario)
    (run_dir / "manifest.json").write_text(json.dumps(manifest))
    if place_network:
        solved = project_dir(project) / _solved_path(scenario)
        solved.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(QA_NETWORK, solved)
    return run


def _run_source(run: Run) -> dict[str, Any]:
    return {"kind": "run", "run_id": str(run.id)}


def _render(client: TestClient, token: str, **body: object) -> httpx.Response:
    body.setdefault("plot_id", "capacity_mix")
    return client.post(
        f"{AGENT_PREFIX}/figures/render",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
    )


def _meta(project: Project, session: AgentSession, dirname: str) -> dict[str, Any]:
    path = session_dir(project, session.id) / "figures" / dirname / "meta.json"
    return json.loads(path.read_text())


# --- rendering ----------------------------------------------------------


def test_render_capacity_mix_from_a_run_source(client: TestClient, db: Session) -> None:
    user = add_user(db, UserRole.ADMIN)
    project = _new_project(db, user)
    token, session = _mint_turn(db, user, project)
    run = _bundle_run(db, project, session)

    r = _render(client, token, sources=[_run_source(run)])

    assert r.status_code == 201, r.text
    body = r.json()
    assert body["figure_id"] == "1-capacity_mix/figure.png"
    assert body["interactive_id"] == "1-capacity_mix/figure.html"
    assert body["plot_id"] == "capacity_mix"

    meta = _meta(project, session, "1-capacity_mix")
    assert meta["source"] == {
        "kind": "run",
        "run_id": str(run.id),
        "scenario": "study",
        "path": _solved_path("study"),
    }
    assert str(project_dir(project)) not in json.dumps(meta["source"])
    assert "solve different planning horizons" not in meta["caption"]

    png_url = f"{AGENT_PREFIX}/sessions/{session.id}/figures/{body['figure_id']}"
    png = client.get(png_url)
    assert png.status_code == 200
    assert png.headers["content-type"].startswith("image/png")

    html = client.get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{body['interactive_id']}"
    )
    assert html.status_code == 200
    assert html.headers["content-type"].startswith("text/html")
    assert html.headers["content-security-policy"] == "sandbox allow-scripts"


def test_render_network_source_with_a_run_reference(
    client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    project = _new_project(db, user)
    token, session = _mint_turn(db, user, project)
    reference = _bundle_run(db, project, session, scenario="reference")
    # A second copy elsewhere in the workdir stands in for another network,
    # identical content to the reference so the house comparison is not skipped.
    other = project_dir(project) / "results" / "run" / "networks" / "net.nc"
    other.parent.mkdir(parents=True)
    shutil.copy(QA_NETWORK, other)

    r = _render(
        client,
        token,
        sources=[{"kind": "network", "path": "results/run/networks/net.nc"}],
        reference=_run_source(reference),
    )

    assert r.status_code == 201, r.text
    meta = _meta(project, session, "1-capacity_mix")
    assert meta["source"] == {"kind": "network", "path": "results/run/networks/net.nc"}
    assert "solve different planning horizons" not in meta["caption"]


def test_render_compare_scenarios_across_two_runs(
    client: TestClient, db: Session
) -> None:
    """A set card takes the runs as its labelled set, reference first, and
    its meta source lists every run id."""
    user = add_user(db, UserRole.ADMIN)
    project = _new_project(db, user)
    token, session = _mint_turn(db, user, project)
    reference = _bundle_run(db, project, session, scenario="reference")
    tight = _bundle_run(db, project, session, scenario="tight-cap")

    r = _render(
        client,
        token,
        plot_id="compare_scenarios",
        sources=[_run_source(reference), _run_source(tight)],
    )

    assert r.status_code == 201, r.text
    meta = _meta(project, session, "1-compare_scenarios")
    source_text = json.dumps(meta["source"])
    assert str(reference.id) in source_text
    assert str(tight.id) in source_text
    assert "reference" in source_text
    assert "tight-cap" in source_text


def test_set_card_with_one_source_is_422_naming_the_shape(
    client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    project = _new_project(db, user)
    token, session = _mint_turn(db, user, project)
    run = _bundle_run(db, project, session)

    r = _render(client, token, plot_id="compare_scenarios", sources=[_run_source(run)])

    assert r.status_code == 422, r.text
    assert "two or more sources" in r.json()["detail"]


def test_single_card_with_two_sources_is_422_naming_the_shape(
    client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    project = _new_project(db, user)
    token, session = _mint_turn(db, user, project)
    a = _bundle_run(db, project, session, scenario="a")
    b = _bundle_run(db, project, session, scenario="b")

    r = _render(client, token, sources=[_run_source(a), _run_source(b)])

    assert r.status_code == 422, r.text
    assert "exactly one source" in r.json()["detail"]


def test_second_render_gets_index_two(client: TestClient, db: Session) -> None:
    user = add_user(db, UserRole.ADMIN)
    project = _new_project(db, user)
    token, session = _mint_turn(db, user, project)
    run = _bundle_run(db, project, session)

    first = _render(client, token, sources=[_run_source(run)])
    second = _render(client, token, sources=[_run_source(run)])

    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert first.json()["figure_id"] == "1-capacity_mix/figure.png"
    assert second.json()["figure_id"] == "2-capacity_mix/figure.png"


def test_render_retries_the_index_when_its_dir_is_already_claimed(
    client: TestClient, db: Session
) -> None:
    """Two concurrent renders can compute the same next index before either
    creates its dir. Pre-creating the computed dir stands in for that race:
    the render must claim the next free index instead of overwriting it."""
    user = add_user(db, UserRole.ADMIN)
    project = _new_project(db, user)
    token, session = _mint_turn(db, user, project)
    run = _bundle_run(db, project, session)

    contested = session_dir(project, session.id) / "figures" / "1-capacity_mix"
    contested.mkdir(parents=True)

    r = _render(client, token, sources=[_run_source(run)])

    assert r.status_code == 201, r.text
    assert r.json()["figure_id"] == "2-capacity_mix/figure.png"


# --- errors ---------------------------------------------------------------


def test_unknown_card_is_422_listing_cards(client: TestClient, db: Session) -> None:
    user = add_user(db, UserRole.ADMIN)
    project = _new_project(db, user)
    token, session = _mint_turn(db, user, project)
    run = _bundle_run(db, project, session)

    r = _render(client, token, plot_id="not_a_card", sources=[_run_source(run)])

    assert r.status_code == 422, r.text
    assert "capacity_mix" in r.json()["detail"]


def test_bad_params_is_422_with_legal_values(client: TestClient, db: Session) -> None:
    user = add_user(db, UserRole.ADMIN)
    project = _new_project(db, user)
    token, session = _mint_turn(db, user, project)
    run = _bundle_run(db, project, session)

    r = _render(client, token, params={"not_a_param": 1}, sources=[_run_source(run)])

    assert r.status_code == 422, r.text
    assert "Legal params" in r.json()["detail"]


def test_run_without_a_network_is_422_naming_status(
    client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    project = _new_project(db, user)
    token, session = _mint_turn(db, user, project)
    run = _bundle_run(
        db, project, session, status=RunStatus.RUNNING, place_network=False
    )

    r = _render(client, token, sources=[_run_source(run)])

    assert r.status_code == 422, r.text
    assert "RUNNING" in r.json()["detail"]


def test_another_sessions_run_is_422(client: TestClient, db: Session) -> None:
    user = add_user(db, UserRole.ADMIN)
    project = _new_project(db, user)
    _token, other_session = _mint_turn(db, user, project)
    run = _bundle_run(db, project, other_session)
    token, _session = _mint_turn(db, user, project)

    r = _render(client, token, sources=[_run_source(run)])

    assert r.status_code == 422, r.text
    assert "not one of this session's runs" in r.json()["detail"]


def test_corrupt_meta_json_is_422_and_does_not_consume_the_index(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A card that claims success but writes an unreadable meta.json must not
    leak a 500, and its half-written outdir must not squat on the index."""
    user = add_user(db, UserRole.ADMIN)
    project = _new_project(db, user)
    token, session = _mint_turn(db, user, project)
    run = _bundle_run(db, project, session)

    real_run = subprocess.run

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        outdir = Path(cmd[cmd.index("--outdir") + 1])
        outdir.mkdir(parents=True, exist_ok=True)
        (outdir / "meta.json").write_text("not json")
        return subprocess.CompletedProcess(cmd, 0, stdout="emitted: ...\n", stderr="")

    monkeypatch.setattr(process_command.subprocess, "run", fake_run)

    r = _render(client, token, sources=[_run_source(run)])

    assert r.status_code == 422, r.text
    assert "meta.json" in r.json()["detail"]
    outdir = session_dir(project, session.id) / "figures" / "1-capacity_mix"
    assert not outdir.exists()

    monkeypatch.setattr(process_command.subprocess, "run", real_run)
    second = _render(client, token, sources=[_run_source(run)])
    assert second.status_code == 201, second.text
    assert second.json()["figure_id"] == "1-capacity_mix/figure.png"


def test_render_without_project_is_409(client: TestClient, db: Session) -> None:
    user = add_user(db, UserRole.ADMIN)
    session = AgentSession(user_id=user.id)
    db.add(session)
    db.flush()
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    token = mint_turn_token(user.id, turn.id)

    r = _render(client, token, sources=[{"kind": "network", "path": "x.nc"}])

    assert r.status_code == 409


# --- cards listing ----------------------------------------------------------


def test_cards_route_lists_ids_and_index(client: TestClient, db: Session) -> None:
    user = add_user(db, UserRole.ADMIN)
    session = AgentSession(user_id=user.id)
    db.add(session)
    db.flush()
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    token = mint_turn_token(user.id, turn.id)

    r = client.get(
        f"{AGENT_PREFIX}/figures/cards",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert "capacity_mix" in body["cards"]
    assert "capacity_mix" in body["index"]
