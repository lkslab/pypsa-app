"""The run routes end-to-end, on the same 401/403/404 ladder as networks.

Runs are seeded in a terminal status so the detail route does not try to sync
from a Snakedispatch backend that does not exist in a test.
"""

import shutil
import threading
import time
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prefect.exceptions import ObjectNotFound
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    Run,
    RunJob,
    RunJobStatus,
    RunStatus,
    SnakedispatchBackend,
    User,
    UserRole,
    UserStatus,
    Visibility,
)
from pypsa_app.backend.services import run_dispatch, run_logs, run_storage
from pypsa_app.backend.services.backend_registry import LOCAL_BACKEND_URL
from pypsa_app.backend.services.project_workdir import project_dir
from pypsa_app.backend.services.run_status import TERMINAL_STATUSES
from pypsa_app.backend.tasks import run_flow
from snakedispatch.models import JobCreate, JobStatusResponse
from tests.helpers.compute import FakeComputeBackend, install_fake_backend
from tests.helpers.git import git

pytestmark = pytest.mark.prefect

JSON = {"Accept": "application/json"}


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((runs_router, "/runs"))


def add_user(
    db: Session,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=status)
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
    project = Project(
        user_id=owner.id, name="p", instance_visible=visibility == Visibility.PUBLIC
    )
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

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["id"] == str(run.id)
    assert body["status"] == "COMPLETED"
    assert body["owner"]["username"] == "system"
    assert body["backend"]["name"] == "local"
    assert body["networks"] == []


def test_get_own_run_carries_exit_code(app: FastAPI, db: Session) -> None:
    run = add_run(db, admin_user(db))
    run.exit_code = 0
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    assert res.json()["exit_code"] == 0


def test_get_run_status_reason_is_null_for_a_fresh_run(
    app: FastAPI, db: Session
) -> None:
    run = add_run(db, admin_user(db))

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    assert res.json()["status_reason"] is None


def test_get_run_carries_stored_status_reason(app: FastAPI, db: Session) -> None:
    run = add_run(db, admin_user(db))
    run.status_reason = "The run exceeded the maximum allowed duration and was stopped"
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    assert (
        res.json()["status_reason"]
        == "The run exceeded the maximum allowed duration and was stopped"
    )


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


def test_get_run_for_an_inflight_hpc_run_returns_the_row_without_touching_the_client(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Status is the wrapper flow's/poller's job, and progress now comes off
    that same flow's own monitor tick (``tasks/run_flow.py``), not a live read
    here. GET must never touch the Snakedispatch client for an HPC run."""
    owner = admin_user(db)
    hpc_backend = _add_hpc_backend(db)
    project = add_pinned_project(db, owner, "https://example.invalid/wf.git")
    run = Run(
        id=uuid.uuid4(),
        user_id=owner.id,
        backend_id=hpc_backend.id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
        total_job_count=9,
        jobs_finished=4,
    )
    db.add(run)
    db.commit()

    def _boom(_bid: uuid.UUID) -> None:
        msg = "get_run must not touch the Snakedispatch client for an HPC run"
        raise AssertionError(msg)

    monkeypatch.setattr(app.state.backend_registry, "get_backend", _boom)
    monkeypatch.setattr(app.state.backend_registry, "require_backend", _boom)

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "RUNNING"
    assert body["total_job_count"] == 9
    assert body["jobs_finished"] == 4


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
    authenticate_as(app, add_user(db, status=UserStatus.PENDING))

    res = TestClient(app).get("/runs/")

    assert res.status_code == 403


def test_invalid_filter_q_is_422(app: FastAPI) -> None:
    res = TestClient(app).get("/runs/", params={"filter_q": "not json"})

    assert res.status_code == 422


def test_disallowed_sort_by_is_422(app: FastAPI) -> None:
    res = TestClient(app).get("/runs/", params={"sort_by": "bogus"})

    assert res.status_code == 422
    assert "Cannot sort by" in res.json()["detail"]


# --- local-backend creation: dispatches the run flow ----------------------


def add_local_backend(db: Session) -> SnakedispatchBackend:
    b = SnakedispatchBackend(name="local", url=LOCAL_BACKEND_URL, is_active=True)
    db.add(b)
    db.commit()
    return b


def add_pinned_project(db: Session, owner: User, workflow_url: str) -> Project:
    """A provisioned project pinned to ``workflow_url``, with a marker clone on disk.

    Only ``has_workflow_clone``'s presence check needs satisfying here, not a
    real git repository — the flow's own git operations on this empty ``.git``
    are exactly what makes the FAILED-fast tests below fail fast.
    """
    project = Project(user_id=owner.id, name="p", workflow_url=workflow_url)
    db.add(project)
    db.commit()
    (project_dir(project) / ".git").mkdir(parents=True, exist_ok=True)
    return project


def test_local_run_creation_returns_queued_with_the_flow_run_id(
    app: FastAPI, db: Session, tmp_path
) -> None:
    """The row's id is the Prefect flow-run id, and the eager seam drives it on.

    The workflow points at a path with nothing behind it, and the marker
    ``.git`` the fixture drops in is not a real repository, so the flow's own
    ``git remote get-url`` fails fast (no network, no fixture repo needed) and
    the row lands on FAILED — proof the flow found and updated the very row
    the route just created, by the id the route handed back.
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


def test_local_run_creation_is_503_when_the_prefect_api_is_not_listening_yet(
    app: FastAPI, db: Session, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Local mode boots its ephemeral API behind the HTTP server, so a request
    landing in that window cannot connect at all."""
    owner = admin_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    add_local_backend(db)

    async def _unreachable(*args: object, **kwargs: object) -> None:
        raise httpx.ConnectError("All connection attempts failed")

    monkeypatch.setattr(run_dispatch, "arun_deployment", _unreachable)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 503
    assert "starting up" in res.json()["detail"]


# --- HPC-backend creation: dispatches the snakedispatch wrapper flow -----


def add_hpc_backend(db: Session, name: str = "hpc") -> SnakedispatchBackend:
    b = SnakedispatchBackend(name=name, url=f"http://{name}.invalid", is_active=True)
    db.add(b)
    db.commit()
    return b


def test_hpc_run_creation_returns_queued_with_the_flow_run_id(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row's id is the wrapper flow's own run id, same shape as the local
    path; only the flow itself later fills in ``git_sha``, the launcher's own
    "a job exists" signal, once it submits. Blocks the stub client inside
    ``create`` so the assertion on the freshly created row cannot race the
    flow's own background thread.
    """
    owner = admin_user(db)
    workflow = "https://example.invalid/wf.git"
    project = add_pinned_project(db, owner, workflow)
    backend = add_hpc_backend(db)
    submitted = threading.Event()
    release = threading.Event()

    class _BlockingClient:
        def create(self, job_id: str, spec: JobCreate) -> JobStatusResponse:
            submitted.set()
            release.wait(timeout=5)
            return JobStatusResponse(
                job_id=job_id, state="exited", exit_code=0, git_sha="a" * 40
            )

    monkeypatch.setattr(run_flow, "compute_backend_for", lambda _b: _BlockingClient())

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={
            "project_id": str(project.id),
            "workflow": workflow,
            "backend_id": str(backend.id),
        },
    )

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["status"] == "QUEUED"
    run_id = uuid.UUID(body["id"])

    assert submitted.wait(timeout=5), "flow never reached submission"
    with new_session() as session:
        row = session.get(Run, run_id)
        assert row is not None
        assert row.status == RunStatus.QUEUED
        assert row.git_sha is None

    release.set()
    row = None
    for _ in range(100):
        with new_session() as session:
            row = session.get(Run, run_id)
        if row is not None and row.git_sha is not None:
            break
        time.sleep(0.05)

    assert row is not None
    # The launcher is keyed by whatever job id the caller picks, so the
    # wrapper flow submits under the run's own id.
    assert row.git_sha == "a" * 40


# --- error/failed_job, app-side logs, jobs, cancel, delete ---------------


def _add_hpc_backend(db: Session) -> SnakedispatchBackend:
    b = SnakedispatchBackend(
        name=f"hpc-{uuid.uuid4().hex[:6]}", url="http://hpc.invalid", is_active=True
    )
    db.add(b)
    db.commit()
    return b


def test_get_run_carries_error_and_failed_job_for_a_run_with_a_failed_job_row(
    app: FastAPI, db: Session
) -> None:
    run = add_run(db, admin_user(db))
    run.error = "solve_network failed"
    db.commit()
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="solve_network",
            status=RunJobStatus.FAILED,
            error_message="it broke",
        )
    )
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["error"] == "solve_network failed"
    assert body["failed_job"]["snakemake_job_id"] == 1
    assert body["failed_job"]["rule"] == "solve_network"
    assert body["failed_job"]["error_message"] == "it broke"


def test_get_run_error_and_failed_job_are_null_by_default(
    app: FastAPI, db: Session
) -> None:
    run = add_run(db, admin_user(db))

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["error"] is None
    assert body["failed_job"] is None


def test_get_run_jobs_returns_rows_aggregates_and_rulegraph(
    app: FastAPI, db: Session
) -> None:
    run = add_run(db, admin_user(db))
    run.rulegraph = {"nodes": ["solve_network"]}
    db.commit()
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="solve_network",
            status=RunJobStatus.COMPLETED,
            wall_seconds=1.5,
        )
    )
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=2,
            rule="solve_network",
            status=RunJobStatus.FAILED,
        )
    )
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}/jobs")

    assert res.status_code == 200
    body = res.json()
    assert [j["snakemake_job_id"] for j in body["jobs"]] == [1, 2]
    assert len(body["rules"]) == 1
    assert body["rules"][0]["rule"] == "solve_network"
    assert body["rules"][0]["jobs"] == 2
    assert body["rules"][0]["completed"] == 1
    assert body["rules"][0]["failed"] == 1
    assert body["rulegraph"] == {"nodes": ["solve_network"]}


def test_get_run_jobs_404s_for_a_strangers_private_run(
    app: FastAPI, db: Session
) -> None:
    run = add_run(db, add_user(db), Visibility.PRIVATE)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/runs/{run.id}/jobs")

    assert res.status_code == 404


def test_run_logs_sse_yields_one_frame_per_line_and_ends_done_on_terminal_row(
    app: FastAPI, db: Session
) -> None:
    """No backend, no Prefect, no job id: only the app-side console log and
    the row's own (already-terminal) status."""
    run = add_run(db, admin_user(db))
    run_storage.append_console(run.id, "line one\nline two\n")

    res = TestClient(app).get(f"/runs/{run.id}/logs")

    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/event-stream")
    body = res.text
    assert "data: line one\n\n" in body
    assert "data: line two\n\n" in body
    assert body.endswith("event: done\ndata: \n\n")


def test_run_logs_text_format_returns_the_file_content(
    app: FastAPI, db: Session
) -> None:
    run = add_run(db, admin_user(db))
    run_storage.append_console(run.id, "line one\nline two\n")

    res = TestClient(app).get(f"/runs/{run.id}/logs", params={"format": "text"})

    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/plain")
    assert res.text == "line one\nline two\n"


def test_run_logs_on_a_running_row_with_an_empty_file_ends_once_flipped_terminal(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that has not launched yet (nothing in its log) streams nothing
    until its row turns terminal, then ends — proof the log route needs no
    job id at all to know when to stop."""
    monkeypatch.setattr(run_logs, "LOG_POLL_INTERVAL", 0.01)
    run = add_run(db, admin_user(db))
    run.status = RunStatus.RUNNING
    db.commit()
    run_id = run.id

    def _flip() -> None:
        time.sleep(0.05)
        with new_session() as s:
            row = s.get(Run, run_id)
            row.status = RunStatus.COMPLETED
            s.commit()

    threading.Thread(target=_flip, daemon=True).start()

    res = TestClient(app).get(f"/runs/{run_id}/logs")

    assert res.status_code == 200
    assert res.text == "event: done\ndata: \n\n"


def _new_local_flow_run_id() -> uuid.UUID:
    """A fresh Prefect flow run, left unexecuted so its state stays non-terminal."""
    from prefect.client.orchestration import get_client

    with get_client(sync_client=True) as client:
        flow_run = client.create_flow_run(run_flow.run_workflow_flow)
    return flow_run.id


def add_non_terminal_local_run(db: Session, owner: User, project: Project) -> Run:
    """A RUNNING run backed by a real, never-executed flow run."""
    run = Run(
        id=_new_local_flow_run_id(),
        user_id=owner.id,
        backend_id=add_local_backend(db).id,
        project_id=project.id,
        workflow="https://example.invalid/wf",
        status=RunStatus.RUNNING,
        visibility=Visibility.PRIVATE,
    )
    db.add(run)
    db.commit()
    return run


def test_local_run_cancel_marks_row_cancelled(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner, Visibility.PRIVATE)
    run = add_non_terminal_local_run(db, owner, project)

    res = TestClient(app).post(f"/runs/{run.id}/cancel")

    assert res.status_code == 200
    db.refresh(run)
    assert run.status == RunStatus.CANCELLED
    # A cancelled QUEUED run never went through a flow's own terminal write
    # (nothing was ever RUNNING to settle), so the route itself is the only
    # thing that can stamp completed_at.
    assert run.completed_at is not None


def test_local_run_delete_of_a_non_terminal_run_cancels_the_flow(
    app: FastAPI, db: Session
) -> None:
    from prefect.client.orchestration import get_client

    owner = admin_user(db)
    project = add_project(db, owner, Visibility.PRIVATE)
    run = add_non_terminal_local_run(db, owner, project)
    run_id = run.id

    res = TestClient(app).delete(f"/runs/{run_id}")

    assert res.status_code == 200
    with new_session() as session:
        assert session.get(Run, run_id) is None
    with get_client(sync_client=True) as client:
        flow_run = client.read_flow_run(run_id)
    assert flow_run.state is not None
    assert flow_run.state.type.value == "CANCELLING"


def test_cancel_calls_the_compute_backend_and_fires_the_callback_once(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services import callback as callback_module

    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        callback_module, "_post", lambda url, payload: calls.append((url, payload))
    )
    owner = admin_user(db)
    project = add_project(db, owner, Visibility.PRIVATE)
    b = _add_hpc_backend(db)
    fake = install_fake_backend(
        monkeypatch,
        FakeComputeBackend(statuses=[JobStatusResponse(job_id="x", state="running")]),
    )
    app.state.backend_registry.register(b.id, b.name, b.url)
    run = Run(
        id=uuid.uuid4(),
        user_id=owner.id,
        backend_id=b.id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
        callback_url="https://example.invalid/hook",
    )
    db.add(run)
    db.commit()

    res = TestClient(app).post(f"/runs/{run.id}/cancel")

    assert res.status_code == 200
    db.refresh(run)
    assert run.status == RunStatus.CANCELLED
    assert run.completed_at is not None
    assert fake.cancelled == [str(run.id)]
    assert len(calls) == 1
    assert calls[0][1]["status"] == "CANCELLED"


def test_delete_calls_the_backend_removes_job_rows_and_storage(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner, Visibility.PRIVATE)
    b = _add_hpc_backend(db)
    fake = install_fake_backend(
        monkeypatch,
        FakeComputeBackend(
            statuses=[JobStatusResponse(job_id="x", state="exited", exit_code=0)]
        ),
    )
    app.state.backend_registry.register(b.id, b.name, b.url)
    run = Run(
        id=uuid.uuid4(),
        user_id=owner.id,
        backend_id=b.id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()
    run_id = run.id
    db.add(
        RunJob(
            run_id=run_id,
            snakemake_job_id=1,
            rule="solve",
            status=RunJobStatus.COMPLETED,
        )
    )
    db.commit()
    run_storage.append_console(run_id, "hello\n")
    storage_dir = run_storage.run_dir(run_id)
    assert storage_dir.is_dir()

    res = TestClient(app).delete(f"/runs/{run_id}")

    assert res.status_code == 200
    assert fake.deleted == [str(run_id)]
    with new_session() as s:
        assert s.get(Run, run_id) is None
        assert s.scalars(select(RunJob).where(RunJob.run_id == run_id)).all() == []
    assert not storage_dir.exists()


def test_delete_of_a_terminal_run_does_not_ask_prefect(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services import run_control

    calls: list[uuid.UUID] = []

    async def _fake_cancel(run_id: uuid.UUID) -> None:
        calls.append(run_id)

    monkeypatch.setattr(run_control, "cancel_prefect_run", _fake_cancel)
    run = add_run(db, admin_user(db))  # COMPLETED by default: terminal

    res = TestClient(app).delete(f"/runs/{run.id}")

    assert res.status_code == 200
    assert calls == []


# --- registered projects run the working tree as-is ----------------------


def registered_project(db: Session, owner: User, path: Path) -> Project:
    """A project whose workdir is the user's own checkout at ``path``."""
    path.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", "main", cwd=path)
    (path / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    git("add", ".", cwd=path)
    git("commit", "-q", "-m", "init", cwd=path)
    project = Project(
        user_id=owner.id, name=path.name, path=str(path), workflow_sha="pinned"
    )
    db.add(project)
    db.commit()
    return project


def remote_backend(db: Session) -> SnakedispatchBackend:
    b = SnakedispatchBackend(name="cluster", url="http://cluster.invalid")
    db.add(b)
    db.commit()
    return b


def _wait_terminal(run_id: uuid.UUID) -> Run:
    row = None
    for _ in range(200):
        with new_session() as session:
            row = session.get(Run, run_id)
            if row is not None and row.status in TERMINAL_STATUSES:
                session.expunge(row)
                return row
        time.sleep(0.05)
    msg = f"run {run_id} never settled"
    raise AssertionError(msg)


def test_registered_project_runs_its_directory_in_place(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """The flow records the user's HEAD and dirtiness, touches nothing, and
    leaves the registration pin alone. No pixi here, so it ends FAILED after
    preparation, which is exactly the point where in-place state is written."""
    add_local_backend(db)
    repo = tmp_path / "study"
    project = registered_project(db, admin_user(db), repo)
    head = git("rev-parse", "HEAD", cwd=repo)
    (repo / "Snakefile").write_text("rule all:\n    shell: 'echo edited'\n")

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 201, res.text
    # The run records the tree it ran, not a git URL it never had.
    assert res.json()["workflow"] == str(repo)
    row = _wait_terminal(uuid.UUID(res.json()["id"]))
    assert row.git_sha == head
    assert row.git_dirty is True
    assert "edited" in (repo / "Snakefile").read_text()
    db.expire_all()
    assert db.get(Project, project.id).workflow_sha == "pinned"


def test_registered_project_ignores_a_workflow_and_git_ref_in_the_body(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """``workflow`` and ``git_ref`` no longer exist on ``RunCreate``, so a body
    still carrying them (an older client) changes nothing: pydantic drops the
    unknown fields and the run executes the checkout in place regardless."""
    add_local_backend(db)
    project = registered_project(db, admin_user(db), tmp_path / "study")

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={
            "project_id": str(project.id),
            "workflow": "https://github.com/PyPSA/pypsa-eur",
            "git_ref": "main",
        },
    )

    assert res.status_code == 201, res.text
    assert res.json()["workflow"] == str(tmp_path / "study")
    db.refresh(project)
    assert project.workflow_url is None


def test_registered_project_rejects_extra_files(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """Injected files would land as writes inside the user's own checkout."""
    add_local_backend(db)
    project = registered_project(db, admin_user(db), tmp_path / "study")

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={
            "project_id": str(project.id),
            "extra_files": {"config/extra.yaml": "solver: glpk\n"},
        },
    )

    assert res.status_code == 422
    assert "working tree as-is" in res.json()["detail"]


def test_registered_project_rejects_a_non_local_backend(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """A path on this machine means nothing to a remote executor."""
    remote_backend(db)
    project = registered_project(db, admin_user(db), tmp_path / "study")

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 422
    assert "local backend" in res.json()["detail"]


def test_registered_project_with_a_vanished_directory_is_409(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    add_local_backend(db)
    repo = tmp_path / "study"
    project = registered_project(db, admin_user(db), repo)
    # Any reason the directory is gone yields the same 409.
    shutil.rmtree(repo)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 409
    assert "unavailable" in res.json()["detail"]
