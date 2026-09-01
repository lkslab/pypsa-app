"""The run routes end-to-end, on the same 401/403/404 ladder as networks.

Runs are seeded in a terminal status so the detail route does not try to sync
from a Snakedispatch backend that does not exist in a test.
"""

import time
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prefect.exceptions import ObjectNotFound
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.public import router as public_router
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
from pypsa_app.backend.services import run_dispatch
from pypsa_app.backend.services.backend_registry import LOCAL_BACKEND_URL

JSON = {"Accept": "application/json"}


@pytest.fixture
def app(app_factory) -> FastAPI:
    """Runs plus the unauthenticated public router, which reads the same rows."""
    return app_factory((runs_router, "/runs"), (public_router, "/public"))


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
        id=uuid.uuid4(),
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
    assert [r["id"] for r in body["data"]] == [str(run.id)]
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


def test_public_endpoint_serves_a_public_flagged_run(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db), Visibility.PUBLIC)
    anonymous(app)

    assert TestClient(app).get(f"/public/runs/{run.id}").status_code == 200


def test_public_endpoint_hides_a_public_flagged_run_in_a_private_project(
    app: FastAPI, db: Session
) -> None:
    """The anonymous read path must not leak what require_run already refuses."""
    owner = add_user(db)
    run = add_run(db, owner, Visibility.PUBLIC)
    put_in_project(db, run, add_project(db, owner, Visibility.PRIVATE))
    anonymous(app)

    assert TestClient(app).get(f"/public/runs/{run.id}").status_code == 404


def test_public_endpoint_serves_a_private_flagged_run_in_a_public_project(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    run = add_run(db, owner, Visibility.PRIVATE)
    put_in_project(db, run, add_project(db, owner, Visibility.PUBLIC))
    anonymous(app)

    assert TestClient(app).get(f"/public/runs/{run.id}").status_code == 200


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

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["id"] == str(run.id)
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
    detail = client.get(f"/runs/{agent_run.id}").json()
    assert detail["agent_session_id"] == str(session.id)

    data = client.get("/runs/").json()["data"]
    listed = {r["id"]: r["agent_session_id"] for r in data}
    assert listed[str(agent_run.id)] == str(session.id)
    assert listed[str(manual_run.id)] is None


def test_unknown_run_is_404(app: FastAPI) -> None:
    res = TestClient(app).get(f"/runs/{uuid.uuid4()}")

    assert res.status_code == 404


def test_other_users_private_run_is_404_not_403(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db), Visibility.PRIVATE)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 404


def test_other_users_public_run_is_readable(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db), Visibility.PUBLIC)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200


def test_owner_updates_visibility(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    run = add_run(db, owner)
    authenticate_as(app, owner)

    res = TestClient(app).patch(f"/runs/{run.id}", json={"visibility": "public"})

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

    attached = client.patch(f"/runs/{run.id}", json={"project_id": str(first.id)})
    assert attached.status_code == 200
    assert attached.json()["project_id"] == str(first.id)

    moved = client.patch(f"/runs/{run.id}", json={"project_id": str(second.id)})
    assert moved.json()["project_id"] == str(second.id)

    detached = client.patch(f"/runs/{run.id}", json={"project_id": None})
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
        f"/runs/{run.id}", json={"project_id": str(stranger_project.id)}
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

    res = TestClient(app).patch(f"/runs/{run.id}", json={"visibility": "public"})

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

    res = TestClient(app).patch(f"/runs/{run.id}", json={"visibility": "private"})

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
    assert client.get(f"/runs/{run.id}").status_code == 401


def test_pending_user_gets_403(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db, UserRole.PENDING))

    res = TestClient(app).get("/runs/")

    assert res.status_code == 403


def test_invalid_filter_q_is_422(app: FastAPI) -> None:
    res = TestClient(app).get("/runs/", params={"filter_q": "not json"})

    assert res.status_code == 422


# --- local-backend creation: dispatches the run flow ----------------------


def add_local_backend(db: Session) -> SnakedispatchBackend:
    b = SnakedispatchBackend(name="local", url=LOCAL_BACKEND_URL, is_active=True)
    db.add(b)
    db.commit()
    return b


def add_pinned_project(db: Session, owner: User, workflow_url: str) -> Project:
    project = Project(user_id=owner.id, name="p", workflow_url=workflow_url)
    db.add(project)
    db.commit()
    return project


def test_local_run_creation_returns_queued_with_the_flow_run_id(
    app: FastAPI, db: Session, tmp_path
) -> None:
    """The row's id is the Prefect flow-run id, and the eager seam drives it on.

    The workflow points at a path with nothing behind it, so the flow's own
    ``git clone`` fails fast (no network, no fixture repo needed) and the row
    lands on FAILED — proof the flow found and updated the very row the route
    just created, by the id the route handed back.
    """
    owner = admin_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    add_local_backend(db)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["status"] == "QUEUED"
    run_id = uuid.UUID(body["id"])

    row = None
    for _ in range(100):
        with new_session() as session:
            row = session.get(Run, run_id)
        if row is not None and row.status != RunStatus.QUEUED:
            break
        time.sleep(0.05)

    assert row is not None
    assert row.status == RunStatus.FAILED
    assert row.snakedispatch_job_id is None


def test_local_run_creation_rejects_env_vars(
    app: FastAPI, db: Session, tmp_path
) -> None:
    """Local runs have nowhere to put per-run env vars yet; a silent no-op
    would be worse than a 422."""
    owner = admin_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    add_local_backend(db)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "env_vars": {"FOO": "bar"}},
    )

    assert res.status_code == 422


def test_local_run_creation_is_503_when_the_deployment_is_not_registered_yet(
    app: FastAPI, db: Session, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = admin_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    add_local_backend(db)

    async def _not_found(*args: object, **kwargs: object) -> None:
        raise ObjectNotFound(Exception("no deployment"))

    monkeypatch.setattr(run_dispatch, "arun_deployment", _not_found)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 503
    assert "starting up" in res.json()["detail"]
