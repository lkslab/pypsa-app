"""The run routes end-to-end, on the same 401/403/404 ladder as networks.

Runs are seeded in a terminal status so the detail route does not try to sync
from a Snakedispatch backend that does not exist in a test.
"""

import shutil
import uuid
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    UserRole,
    Visibility,
)
from pypsa_app.backend.services import backend_registry as registry_module


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((runs_router, "/runs"))


def add_user(db: Session, role: UserRole = UserRole.USER) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role)
    db.add(user)
    db.commit()
    return user


def backend(db: Session) -> SnakedispatchBackend:
    """One shared backend row: RunSummary serializes it as required."""
    existing = db.scalar(select(SnakedispatchBackend))
    if existing:
        return existing
    b = SnakedispatchBackend(name="local", url="http://backend.invalid")
    db.add(b)
    db.commit()
    return b


def add_run(
    db: Session,
    owner: User,
    visibility: Visibility = Visibility.PRIVATE,
    workflow: str = "pypsa-eur",
) -> Run:
    run = Run(
        job_id=uuid.uuid4(),
        user_id=owner.id,
        backend_id=backend(db).id,
        workflow=workflow,
        status=RunStatus.COMPLETED,
        visibility=visibility,
    )
    db.add(run)
    db.commit()
    return run


def authenticate_as(app: FastAPI, user: User) -> None:
    user_id = user.id

    async def _override() -> User:
        with new_session() as session:
            return session.get(User, user_id)

    app.dependency_overrides[get_current_user_optional] = _override


def anonymous(app: FastAPI) -> None:
    async def _none() -> None:
        return None

    app.dependency_overrides[get_current_user_optional] = _none


def admin_user(db: Session) -> User:
    return db.scalar(select(User).where(User.username == "system"))


def test_list_runs_shape(app: FastAPI, db: Session) -> None:
    run = add_run(db, admin_user(db))

    res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    body = res.json()
    assert [r["id"] for r in body["data"]] == [str(run.job_id)]
    assert body["meta"]["total"] == 1
    assert body["meta"]["statuses"] == ["COMPLETED"]
    assert body["meta"]["workflows"] == ["pypsa-eur"]


def add_project(db: Session, owner: User, visibility: Visibility) -> Project:
    project = Project(user_id=owner.id, name="p", visibility=visibility)
    db.add(project)
    db.commit()
    return project


def put_in_project(db: Session, run: Run, project: Project) -> None:
    run.project_id = project.id
    db.commit()


def test_a_private_project_hides_a_public_flagged_run_from_the_list(
    app: FastAPI, db: Session
) -> None:
    """The project overrides the row's own flag in SQL, not just in can_access."""
    stranger = add_user(db)
    run = add_run(db, stranger, Visibility.PUBLIC, workflow="theirs-public")
    put_in_project(db, run, add_project(db, stranger, Visibility.PRIVATE))
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    body = res.json()
    assert body["data"] == []
    assert body["meta"]["workflows"] == []


def test_a_public_project_shows_a_private_flagged_run_in_the_list(
    app: FastAPI, db: Session
) -> None:
    stranger = add_user(db)
    run = add_run(db, stranger, Visibility.PRIVATE, workflow="theirs-private")
    put_in_project(db, run, add_project(db, stranger, Visibility.PUBLIC))
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    assert {r["workflow"] for r in res.json()["data"]} == {"theirs-private"}


def test_list_hides_other_users_private_runs(app: FastAPI, db: Session) -> None:
    stranger = add_user(db)
    add_run(db, stranger, Visibility.PRIVATE, workflow="theirs-private")
    add_run(db, stranger, Visibility.PUBLIC, workflow="theirs-public")
    caller = add_user(db)
    add_run(db, caller, Visibility.PRIVATE, workflow="mine")
    authenticate_as(app, caller)

    res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    body = res.json()
    assert {r["workflow"] for r in body["data"]} == {"theirs-public", "mine"}
    # The filter dropdowns are scoped by the same predicate as the rows.
    assert set(body["meta"]["workflows"]) == {"theirs-public", "mine"}


def test_get_own_run(app: FastAPI, db: Session) -> None:
    run = add_run(db, admin_user(db))

    res = TestClient(app).get(f"/runs/{run.job_id}")

    assert res.status_code == 200
    body = res.json()
    assert body["id"] == str(run.job_id)
    assert body["status"] == "COMPLETED"
    assert body["owner"]["username"] == "system"
    assert body["backend"]["name"] == "local"
    assert body["networks"] == []


def test_run_responses_carry_agent_session_id(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    session = AgentSession(user_id=owner.id)
    db.add(session)
    db.commit()
    agent_run = add_run(db, owner)
    agent_run.agent_session_id = session.id
    db.commit()
    manual_run = add_run(db, owner)

    client = TestClient(app)
    detail = client.get(f"/runs/{agent_run.job_id}").json()
    assert detail["agent_session_id"] == str(session.id)

    data = client.get("/runs/").json()["data"]
    listed = {r["id"]: r["agent_session_id"] for r in data}
    assert listed[str(agent_run.job_id)] == str(session.id)
    assert listed[str(manual_run.job_id)] is None


def test_unknown_run_is_404(app: FastAPI) -> None:
    res = TestClient(app).get(f"/runs/{uuid.uuid4()}")

    assert res.status_code == 404


def test_other_users_private_run_is_404_not_403(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db), Visibility.PRIVATE)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/runs/{run.job_id}")

    assert res.status_code == 404


def test_other_users_public_run_is_readable(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db), Visibility.PUBLIC)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/runs/{run.job_id}")

    assert res.status_code == 200


def test_owner_updates_visibility(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    run = add_run(db, owner)
    authenticate_as(app, owner)

    res = TestClient(app).patch(f"/runs/{run.job_id}", json={"visibility": "public"})

    assert res.status_code == 200
    db.refresh(run)
    assert run.visibility == Visibility.PUBLIC


def test_owner_attaches_detaches_and_moves_a_run(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    run = add_run(db, owner, Visibility.PUBLIC)
    first = add_project(db, owner, Visibility.PRIVATE)
    second = add_project(db, owner, Visibility.PRIVATE)
    authenticate_as(app, owner)
    client = TestClient(app)

    attached = client.patch(f"/runs/{run.job_id}", json={"project_id": str(first.id)})
    assert attached.status_code == 200
    assert attached.json()["project_id"] == str(first.id)

    moved = client.patch(f"/runs/{run.job_id}", json={"project_id": str(second.id)})
    assert moved.json()["project_id"] == str(second.id)

    detached = client.patch(f"/runs/{run.job_id}", json={"project_id": None})
    assert detached.json()["project_id"] is None
    db.refresh(run)
    assert run.project_id is None
    # The row's own flag survives the round trip untouched.
    assert run.visibility == Visibility.PUBLIC


def test_attaching_a_run_to_someone_elses_project_is_404(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    run = add_run(db, owner)
    stranger_project = add_project(db, add_user(db), Visibility.PUBLIC)
    authenticate_as(app, owner)

    res = TestClient(app).patch(
        f"/runs/{run.job_id}", json={"project_id": str(stranger_project.id)}
    )

    assert res.status_code == 404
    db.refresh(run)
    assert run.project_id is None


def test_run_patch_without_project_id_leaves_the_attachment(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    run = add_run(db, owner)
    project = add_project(db, owner, Visibility.PRIVATE)
    put_in_project(db, run, project)
    authenticate_as(app, owner)

    res = TestClient(app).patch(f"/runs/{run.job_id}", json={"visibility": "public"})

    assert res.status_code == 200
    db.refresh(run)
    assert run.project_id == project.id


def test_run_list_filters_by_project_and_by_unassigned(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner, Visibility.PRIVATE)
    inside = add_run(db, owner, workflow="inside")
    put_in_project(db, inside, project)
    add_run(db, owner, workflow="loose")
    client = TestClient(app)

    in_project = client.get(
        "/runs/",
        params={
            "filter_q": f'{{"type":"in","field":"project","values":["{project.id}"]}}'
        },
    )
    unassigned = client.get(
        "/runs/",
        params={"filter_q": '{"type":"in","field":"project","values":["none"]}'},
    )

    assert [r["workflow"] for r in in_project.json()["data"]] == ["inside"]
    assert [r["workflow"] for r in unassigned.json()["data"]] == ["loose"]


def test_public_run_is_not_writable_by_a_stranger(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db), Visibility.PUBLIC)
    authenticate_as(app, add_user(db))

    res = TestClient(app).patch(f"/runs/{run.job_id}", json={"visibility": "private"})

    assert res.status_code == 404
    db.refresh(run)
    assert run.visibility == Visibility.PUBLIC


def test_user_without_backends_sees_an_empty_list(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/runs/backends")

    assert res.status_code == 200
    assert res.json() == []


def test_anonymous_gets_401(app: FastAPI, db: Session) -> None:
    run = add_run(db, admin_user(db))
    anonymous(app)
    client = TestClient(app)

    assert client.get("/runs/").status_code == 401
    assert client.get(f"/runs/{run.job_id}").status_code == 401


def test_pending_user_gets_403(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db, UserRole.PENDING))

    res = TestClient(app).get("/runs/")

    assert res.status_code == 403


def test_invalid_filter_q_is_422(app: FastAPI) -> None:
    res = TestClient(app).get("/runs/", params={"filter_q": "not json"})

    assert res.status_code == 422


# --- registered projects run the working tree as-is ----------------------


def mock_client(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Stand in for the snakedispatch client on both registry lookups."""
    client = Mock()
    client.submit_job.side_effect = lambda payload: {
        "job_id": str(uuid.uuid4()),
        "status": "PENDING",
        "workflow": payload["workflow"],
    }
    monkeypatch.setattr(
        registry_module.backend_registry, "require_client", lambda _bid: client
    )
    monkeypatch.setattr(
        registry_module.backend_registry, "get_client", lambda _bid: client
    )
    return client


def registered_project(db: Session, owner: User, path: Path) -> Project:
    """A project whose workdir is the user's own checkout at ``path``.

    Only the `.git` directory matters to the route, which asks whether the
    checkout is still there; the client is mocked, so no real git is needed.
    """
    (path / ".git").mkdir(parents=True, exist_ok=True)
    project = Project(user_id=owner.id, name=path.name, path=str(path))
    db.add(project)
    db.commit()
    return project


def remote_backend(db: Session) -> SnakedispatchBackend:
    b = SnakedispatchBackend(name="cluster", url="http://cluster.invalid")
    db.add(b)
    db.commit()
    return b


def test_registered_project_dispatches_its_directory_in_place(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend(db)
    mock = mock_client(monkeypatch)
    repo = tmp_path / "study"
    project = registered_project(db, admin_user(db), repo)

    res = TestClient(app).post("/runs/", json={"project_id": str(project.id)})

    assert res.status_code == 201, res.text
    payload = mock.submit_job.call_args[0][0]
    assert payload["workdir_path"] == str(repo)
    # A keyed workdir would clone into projects_path instead of the user's tree.
    assert "workdir_key" not in payload
    assert "git_ref" not in payload
    assert payload["workflow"] == str(repo)
    # The run records the tree it ran, not a git URL it never had.
    assert res.json()["workflow"] == str(repo)


def test_registered_project_rejects_a_workflow(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend(db)
    mock = mock_client(monkeypatch)
    project = registered_project(db, admin_user(db), tmp_path / "study")

    res = TestClient(app).post(
        "/runs/",
        json={
            "project_id": str(project.id),
            "workflow": "https://github.com/PyPSA/pypsa-eur",
        },
    )

    assert res.status_code == 422
    assert "working tree as-is" in res.json()["detail"]
    mock.submit_job.assert_not_called()
    db.refresh(project)
    assert project.workflow_url is None


def test_registered_project_rejects_a_git_ref(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend(db)
    mock = mock_client(monkeypatch)
    project = registered_project(db, admin_user(db), tmp_path / "study")

    res = TestClient(app).post(
        "/runs/", json={"project_id": str(project.id), "git_ref": "main"}
    )

    assert res.status_code == 422
    assert "working tree as-is" in res.json()["detail"]
    mock.submit_job.assert_not_called()


def test_registered_project_rejects_extra_files(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Injected files would land as writes inside the user's own checkout."""
    backend(db)
    mock = mock_client(monkeypatch)
    project = registered_project(db, admin_user(db), tmp_path / "study")

    res = TestClient(app).post(
        "/runs/",
        json={
            "project_id": str(project.id),
            "extra_files": {"config/extra.yaml": "solver: glpk\n"},
        },
    )

    assert res.status_code == 422
    assert "working tree as-is" in res.json()["detail"]
    mock.submit_job.assert_not_called()


def test_registered_project_rejects_a_non_local_backend(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path on this machine means nothing to a remote executor."""
    remote_backend(db)
    mock = mock_client(monkeypatch)
    project = registered_project(db, admin_user(db), tmp_path / "study")

    res = TestClient(app).post("/runs/", json={"project_id": str(project.id)})

    assert res.status_code == 422
    assert "local backend" in res.json()["detail"]
    mock.submit_job.assert_not_called()


def test_registered_project_with_a_vanished_directory_is_409(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend(db)
    mock = mock_client(monkeypatch)
    repo = tmp_path / "study"
    project = registered_project(db, admin_user(db), repo)
    # Renamed, deleted, or on an unmounted volume: the same 409 either way.
    shutil.rmtree(repo)

    res = TestClient(app).post("/runs/", json={"project_id": str(project.id)})

    assert res.status_code == 409
    assert "unavailable" in res.json()["detail"]
    mock.submit_job.assert_not_called()


def test_a_run_on_a_registered_project_never_moves_the_pin(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A registered project's pin is set at registration and stays put.

    Its HEAD moves with the user's own commits, so the "earliest git_sha pins
    the project" rule that provisioned projects rely on must not apply here.
    """
    backend(db)
    mock = mock_client(monkeypatch)
    project = registered_project(db, admin_user(db), tmp_path / "study")
    project.workflow_sha = None
    db.commit()
    client = TestClient(app)
    run_id = client.post("/runs/", json={"project_id": str(project.id)}).json()["id"]
    mock.get_job.return_value = {
        "job_id": run_id,
        "status": "RUNNING",
        "git_sha": "0123456789abcdef0123456789abcdef01234567",
        "git_dirty": True,
    }

    detail = client.get(f"/runs/{run_id}")

    assert detail.status_code == 200, detail.text
    assert detail.json()["git_sha"] == "0123456789abcdef0123456789abcdef01234567"
    db.expire_all()
    assert db.get(Project, project.id).workflow_sha is None
