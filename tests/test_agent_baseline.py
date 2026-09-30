"""agent_baseline: finding, dispatching and reading a project's baseline run.

The pure functions (`find_baseline`, `ready_baseline`, `baseline_state`) are
exercised directly over ORM rows against the fixture knowledge base. The
routes are exercised through the back-channel with a minted turn token, the
`_eager_flow_runs` seam and a fake `pixi` shim so a local dispatch actually
completes, same as `tests/test_local_runs.py`.
"""

import os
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
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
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
    UserRole,
    UserStatus,
)
from pypsa_app.backend.services.agent.baseline import (
    BaselineError,
    baseline_state,
    ensure_baseline,
    find_baseline,
    read_variant,
    ready_baseline,
)
from pypsa_app.backend.services.projects.workdir import (
    baseline_config_relpath,
    project_dir,
    write_baseline_config,
)
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.utils.agent_token import mint_turn_token
from tests.helpers.git import mark_checkout

pytestmark = pytest.mark.prefect

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
MODEL = "pypsa-eur"
DEFAULT_VARIANT = "config.yaml"
# What the fixture's GB baseline overlay renders to, per test_baseline_profile.py.
SOLVED_PATH = "results/baseline/networks/base_s_5__168H_2050.nc"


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


def _materialize_config_default(root: Path) -> None:
    """The one file `effective_config` needs before an overlay merges: the
    `opts` fallback the fixture's overlay leaves for the workflow default."""
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "config" / "config.default.yaml").write_text(
        yaml.safe_dump({"scenario": {"opts": [""]}})
    )


@pytest.fixture
def project_env(app: FastAPI, db: Session) -> tuple[Session, Project]:
    """A provisioned project with a materialized workdir, ready for overlays."""
    user = db.scalar(select(User).where(User.username == "system"))
    project = Project(name="p", workflow_sha="a" * 40)
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    root = project_dir(project)
    mark_checkout(root)
    _materialize_config_default(root)
    return db, project


def _baseline_run(
    db: Session, project: Project, variant: str, status: RunStatus
) -> Run:
    overlay = read_variant(KNOWLEDGE_ROOT, MODEL, variant)
    relpath = write_baseline_config(project, variant, overlay)
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="https://example.invalid/wf",
        configfile=relpath,
        kind="baseline",
        status=status,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


# --- pure functions ---------------------------------------------------------


def test_find_baseline_ignores_dead_runs(project_env) -> None:
    db, project = project_env
    _baseline_run(db, project, DEFAULT_VARIANT, RunStatus.FAILED)
    live = _baseline_run(db, project, DEFAULT_VARIANT, RunStatus.RUNNING)

    found = find_baseline(db, project, DEFAULT_VARIANT)

    assert found is not None
    assert found.id == live.id


def test_find_baseline_scopes_by_variant(project_env) -> None:
    db, project = project_env
    _baseline_run(db, project, DEFAULT_VARIANT, RunStatus.COMPLETED)
    de_run = _baseline_run(db, project, "config.de.yaml", RunStatus.COMPLETED)

    found = find_baseline(db, project, "config.de.yaml")

    assert found is not None
    assert found.id == de_run.id


def test_find_baseline_returns_none_without_a_run(project_env) -> None:
    db, project = project_env

    assert find_baseline(db, project, DEFAULT_VARIANT) is None


def test_baseline_state_renders_solved_path_and_variant(project_env) -> None:
    db, project = project_env
    run = _baseline_run(db, project, DEFAULT_VARIANT, RunStatus.COMPLETED)

    state = baseline_state(project, run, model=MODEL)

    assert state.run_id == run.id
    assert state.status == RunStatus.COMPLETED
    assert state.variant == DEFAULT_VARIANT
    assert state.solved_path == SOLVED_PATH


def test_baseline_state_ready_only_once_the_solved_file_exists(project_env) -> None:
    db, project = project_env
    run = _baseline_run(db, project, DEFAULT_VARIANT, RunStatus.COMPLETED)

    assert baseline_state(project, run, model=MODEL).ready is False

    solved = project_dir(project) / SOLVED_PATH
    solved.parent.mkdir(parents=True)
    solved.write_bytes(b"x")

    assert baseline_state(project, run, model=MODEL).ready is True


def test_baseline_state_not_ready_when_status_is_not_completed(project_env) -> None:
    db, project = project_env
    run = _baseline_run(db, project, DEFAULT_VARIANT, RunStatus.RUNNING)
    solved = project_dir(project) / SOLVED_PATH
    solved.parent.mkdir(parents=True)
    solved.write_bytes(b"x")

    assert baseline_state(project, run, model=MODEL).ready is False


def test_ready_baseline_returns_none_without_a_ready_run(project_env) -> None:
    db, project = project_env
    _baseline_run(db, project, DEFAULT_VARIANT, RunStatus.COMPLETED)

    assert ready_baseline(db, project, model=MODEL) is None


# The `config.de.yaml` overlay only carries `run.name`/`countries`: like the
# real pypsa-eur template, it deep-merges onto the project's own installed
# `config/config.yaml`, here stood in by a copy of the fixture's GB baseline.
def _install_gb_config(project: Project) -> None:
    installed = project_dir(project) / "config" / "config.yaml"
    installed.write_text(read_variant(KNOWLEDGE_ROOT, MODEL, DEFAULT_VARIANT))


def test_ready_baseline_finds_the_ready_run_across_variants(project_env) -> None:
    db, project = project_env
    _install_gb_config(project)
    _baseline_run(db, project, DEFAULT_VARIANT, RunStatus.COMPLETED)
    de_run = _baseline_run(db, project, "config.de.yaml", RunStatus.COMPLETED)
    de_state = baseline_state(project, de_run, model=MODEL)
    de_solved = project_dir(project) / de_state.solved_path
    de_solved.parent.mkdir(parents=True)
    de_solved.write_bytes(b"x")

    assert ready_baseline(db, project, model=MODEL) is not None
    assert ready_baseline(db, project, model=MODEL).id == de_run.id
    # Scoped to the variant whose file was never written, it stays absent.
    assert ready_baseline(db, project, model=MODEL, variant=DEFAULT_VARIANT) is None


# --- ensure_baseline (service level) ----------------------------------------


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
    _materialize_config_default(repo)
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


def _add_backend(
    db: Session, name: str = "local", *, local: bool = True
) -> ComputeBackendRow:
    type_ = BackendType.LOCAL if local else BackendType.SLURM_SSH
    backend = ComputeBackendRow(name=name, type=type_, is_active=True)
    db.add(backend)
    db.commit()
    return backend


async def test_ensure_baseline_supersedes_a_failed_run(
    app: FastAPI, db: Session, tmp_path: Path, pixi: None
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = _local_git_repo(tmp_path)
    project = Project(name="p", path=str(repo))
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    backend = _add_backend(db)
    dead = _baseline_run(db, project, DEFAULT_VARIANT, RunStatus.FAILED)

    run, created = await ensure_baseline(
        db,
        user=user,
        session=session,
        project=project,
        backend=backend,
        model=MODEL,
        variant=DEFAULT_VARIANT,
    )

    assert created is True
    assert run.id != dead.id
    assert run.kind == "baseline"


async def test_ensure_baseline_missing_registered_dir_error_omits_the_path(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """A registered project whose directory lost its `.git` (moved, deleted)
    must fail with a client-facing message that never echoes the host path."""
    user = db.scalar(select(User).where(User.username == "system"))
    root = tmp_path / "unlinked-repo"
    root.mkdir()
    _materialize_config_default(root)
    project = Project(name="p", path=str(root))
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    backend = _add_backend(db)

    with pytest.raises(BaselineError) as exc_info:
        await ensure_baseline(
            db,
            user=user,
            session=session,
            project=project,
            backend=backend,
            model=MODEL,
            variant=DEFAULT_VARIANT,
        )

    message = str(exc_info.value)
    assert str(root) not in message
    assert "unavailable" in message


# --- back-channel routes -----------------------------------------------------


def _mint_turn_with_registered_project(
    db: Session, user: User, repo: Path
) -> tuple[str, Project]:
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
    return mint_turn_token(user.id, turn.id), project


def _mint_turn_with_bare_project(db: Session, user: User) -> str:
    """A session in a fresh, unpinned project, enough for routes that never
    touch a workdir.
    """
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.flush()
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return mint_turn_token(user.id, turn.id)


def test_variants_route_lists_default_variant_first(
    client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token = _mint_turn_with_bare_project(db, user)

    r = client.get(
        f"{AGENT_PREFIX}/baseline/variants",
        params={"model": MODEL},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["model"] == MODEL
    assert body["variants"][0] == DEFAULT_VARIANT
    assert "config.de.yaml" in body["variants"]


def test_get_baseline_without_a_run_is_404(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    token, _project = _mint_turn_with_registered_project(db, user, repo)

    r = client.get(
        f"{AGENT_PREFIX}/baseline",
        params={"model": MODEL, "variant": DEFAULT_VARIANT},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 404


def test_get_baseline_with_missing_overlay_is_409(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    """A completed baseline run whose overlay was never written (or has since
    gone missing) answers 409, converted by `baseline_state` itself with no
    route-level except needed."""
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    token, project = _mint_turn_with_registered_project(db, user, repo)
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="https://example.invalid/wf",
        configfile=baseline_config_relpath(DEFAULT_VARIANT),
        kind="baseline",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()

    r = client.get(
        f"{AGENT_PREFIX}/baseline",
        params={"model": MODEL, "variant": DEFAULT_VARIANT},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "Baseline overlay is missing from the workdir"


def test_variants_route_unknown_model_is_422(client: TestClient, db: Session) -> None:
    """The knowledge fixture carries no `pypsa-earth` recipe, so `list_variants`
    raises `ProfileError`, answered directly by the DomainError handler."""
    user = add_user(db, UserRole.ADMIN)
    token = _mint_turn_with_bare_project(db, user)

    r = client.get(
        f"{AGENT_PREFIX}/baseline/variants",
        params={"model": "pypsa-earth"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422, r.text
    assert "pypsa-earth" in r.json()["detail"]


def test_post_baseline_creates_a_run_and_is_idempotent(
    client: TestClient, db: Session, tmp_path: Path, pixi: None
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    token, _project = _mint_turn_with_registered_project(db, user, repo)
    _add_backend(db)

    first = client.post(
        f"{AGENT_PREFIX}/baseline",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["created"] is True
    assert body["name"] == DEFAULT_VARIANT
    run_id = uuid.UUID(body["run_id"])
    assert body["ref"] == f':run{{id="{run_id}"}}'
    row = db.get(Run, run_id)
    assert row.kind == "baseline"
    assert row.configfile == ".pypsa-app/baselines/config.yaml"
    assert row.snakemake_args[-1] == SOLVED_PATH

    second = client.post(
        f"{AGENT_PREFIX}/baseline",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert second.status_code == 200, second.text
    assert second.json()["created"] is False
    assert second.json()["run_id"] == body["run_id"]

    get = client.get(
        f"{AGENT_PREFIX}/baseline",
        params={"model": MODEL, "variant": DEFAULT_VARIANT},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get.status_code == 200, get.text
    assert get.json()["created"] is False
    assert get.json()["run_id"] == body["run_id"]


def test_post_baseline_on_an_hpc_backend_is_422(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    token, _project = _mint_turn_with_registered_project(db, user, repo)
    _add_backend(db, name="remote", local=False)

    r = client.post(
        f"{AGENT_PREFIX}/baseline",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422, r.text


def test_post_baseline_beside_a_cluster_lands_on_local(
    client: TestClient, db: Session, tmp_path: Path, pixi: None
) -> None:
    """No name with the local sentinel beside a cluster picks local, not a 400."""
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    token, _project = _mint_turn_with_registered_project(db, user, repo)
    local = _add_backend(db)
    _add_backend(db, name="zecm", local=False)

    r = client.post(
        f"{AGENT_PREFIX}/baseline",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200, r.text
    assert db.get(Run, uuid.UUID(r.json()["run_id"])).backend_id == local.id


def test_post_baseline_naming_a_cluster_is_the_local_only_refusal(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    token, _project = _mint_turn_with_registered_project(db, user, repo)
    _add_backend(db)
    _add_backend(db, name="zecm", local=False)

    r = client.post(
        f"{AGENT_PREFIX}/baseline",
        json={"backend": "zecm"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422, r.text
    assert "local backend" in r.json()["detail"]


def test_post_baseline_naming_an_unknown_backend_is_403(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    repo = _local_git_repo(tmp_path)
    token, _project = _mint_turn_with_registered_project(db, user, repo)
    _add_backend(db)

    r = client.post(
        f"{AGENT_PREFIX}/baseline",
        json={"backend": "no-such"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 403
    assert r.json()["detail"] == "You don't have access to the requested backend"


# --- monitor arming on reuse --------------------------------------------------


def _mint_turn_for_project(db: Session, user: User, project: Project) -> str:
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.flush()
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return mint_turn_token(user.id, turn.id)


def test_post_baseline_reuse_of_a_terminal_run_returns_a_null_monitor(
    client: TestClient, project_env: tuple[Session, Project]
) -> None:
    db, project = project_env
    user = db.scalar(select(User).where(User.username == "system"))
    _baseline_run(db, project, DEFAULT_VARIANT, RunStatus.COMPLETED)
    _add_backend(db)
    token = _mint_turn_for_project(db, user, project)

    r = client.post(
        f"{AGENT_PREFIX}/baseline",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] is False
    assert body["monitor_id"] is None


def test_post_baseline_reuse_of_a_running_run_returns_an_armed_monitor(
    client: TestClient, project_env: tuple[Session, Project]
) -> None:
    db, project = project_env
    user = db.scalar(select(User).where(User.username == "system"))
    run = _baseline_run(db, project, DEFAULT_VARIANT, RunStatus.RUNNING)
    _add_backend(db)
    token = _mint_turn_for_project(db, user, project)

    r = client.post(
        f"{AGENT_PREFIX}/baseline",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] is False
    monitor_id = uuid.UUID(body["monitor_id"])
    with new_session() as fresh:
        monitor = fresh.get(AgentMonitor, monitor_id)
        assert monitor is not None
        assert monitor.subject_id == run.id
        assert monitor.kind == MonitorKind.RUN
        assert monitor.name == DEFAULT_VARIANT
