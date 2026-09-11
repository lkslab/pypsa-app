"""The run routes end-to-end, on the same 401/403/404 ladder as networks.

Runs are seeded in a terminal status so the detail route does not try to sync
from a Snakedispatch backend that does not exist in a test.
"""

import json
import shutil
import sqlite3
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
    RunStatus,
    SnakedispatchBackend,
    User,
    UserRole,
    Visibility,
)
from pypsa_app.backend.services import run_dispatch
from pypsa_app.backend.services.backend_registry import LOCAL_BACKEND_URL
from pypsa_app.backend.services.project_workdir import project_dir, snkmt_db_path
from pypsa_app.backend.services.run_status import TERMINAL_STATUSES
from pypsa_app.backend.tasks import run_hpc
from pypsa_app.backend.tasks.run_local import run_workflow_local_flow
from snakedispatch.models import JobCreate, JobStatusResponse, TailResponse
from tests.helpers.git import git

pytestmark = pytest.mark.prefect

JSON = {"Accept": "application/json"}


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
    that same flow's own poll tick (``tasks/run_hpc.py``), not a live read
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
    authenticate_as(app, add_user(db, UserRole.PENDING))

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

    monkeypatch.setattr(run_hpc, "compute_backend_for", lambda _b: _BlockingClient())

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


# --- local-backend live surfaces: logs, cancel, delete, workflow tab ------


def _run_log_emitting_flow(messages: list[str] | None = None) -> uuid.UUID:
    """Drive a tiny flow that logs the given messages to completion, return its id.

    run_live.prefect_log_sse/prefect_log_text only key off the flow run's id,
    not what flow produced it, so a small ad-hoc flow (the same pattern
    test_agent_resume.py uses for its own local-run log-tail test) is exactly
    as valid a fixture as driving the real run-workflow-local flow through a
    git clone and a pixi shim, without that flow's own startup cost.
    """
    from prefect import flow, get_run_logger
    from prefect.client.orchestration import get_client
    from prefect.flow_engine import run_flow

    lines = messages if messages is not None else ["line one", "line two"]

    @flow(name="test-run-routes-log-flow")
    def _log_flow() -> None:
        logger = get_run_logger()
        for line in lines:
            logger.info(line)

    with get_client(sync_client=True) as client:
        flow_run = client.create_flow_run(_log_flow)
    run_flow(_log_flow, flow_run=flow_run)
    return flow_run.id


def _add_local_run_for_flow(db: Session, owner: User, flow_run_id: uuid.UUID) -> Run:
    run = Run(
        id=flow_run_id,
        user_id=owner.id,
        workflow="local-log-test",
        status=RunStatus.COMPLETED,
        visibility=Visibility.PRIVATE,
    )
    db.add(run)
    db.commit()
    return run


def test_local_run_logs_sse_stream_yields_lines_and_terminates(
    app: FastAPI, db: Session
) -> None:
    run = _add_local_run_for_flow(db, admin_user(db), _run_log_emitting_flow())

    res = TestClient(app).get(f"/runs/{run.id}/logs")

    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/event-stream")
    body = res.text
    assert "data: line one\n\n" in body
    assert "data: line two\n\n" in body
    assert body.endswith("event: done\ndata: \n\n")


def test_local_run_logs_text_format_returns_plain_text(
    app: FastAPI, db: Session
) -> None:
    run = _add_local_run_for_flow(db, admin_user(db), _run_log_emitting_flow())

    res = TestClient(app).get(f"/runs/{run.id}/logs", params={"format": "text"})

    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/plain")
    assert "line one" in res.text
    assert "line two" in res.text
    assert "data:" not in res.text
    assert "event:" not in res.text


def test_local_run_logs_paginate_past_the_servers_page_cap(
    app: FastAPI, db: Session
) -> None:
    """More lines than the server's single-page read_logs limit must not be
    silently truncated at that cap."""
    lines = [f"pageline-{i}" for i in range(250)]
    run = _add_local_run_for_flow(db, admin_user(db), _run_log_emitting_flow(lines))

    res = TestClient(app).get(f"/runs/{run.id}/logs", params={"format": "text"})

    assert res.status_code == 200
    # Prefect's own flow-lifecycle lines ("Beginning flow run...", "Finished
    # in state...") share the stream; filter down to this test's own content.
    body_lines = [
        line for line in res.text.splitlines() if line.startswith("pageline-")
    ]
    assert body_lines == lines


def test_local_run_logs_settle_quickly_once_drained(app: FastAPI, db: Session) -> None:
    """A finished flow with nothing left to drain must not burn the full
    absolute drain ceiling on every read."""
    run = _add_local_run_for_flow(db, admin_user(db), _run_log_emitting_flow())

    start = time.monotonic()
    res = TestClient(app).get(f"/runs/{run.id}/logs", params={"format": "text"})
    elapsed = time.monotonic() - start

    assert res.status_code == 200
    assert elapsed < 5.0


async def test_local_run_logs_text_stream_yields_incrementally() -> None:
    """The text branch reads as a real stream of chunks, not one joined string
    computed to completion before the first byte goes out."""
    from pypsa_app.backend.services import run_live

    flow_run_id = _run_log_emitting_flow(["chunk-one", "chunk-two", "chunk-three"])

    chunks = [chunk async for chunk in run_live.prefect_log_text_stream(flow_run_id)]
    # Prefect's own flow-lifecycle lines share the stream; filter down to
    # this test's own content, which must still arrive as separate chunks.
    own_chunks = [c for c in chunks if c.startswith(b"chunk-")]

    assert own_chunks == [b"chunk-one\n", b"chunk-two\n", b"chunk-three\n"]


def test_local_run_logs_sse_splits_multiline_messages(
    app: FastAPI, db: Session
) -> None:
    """A message with embedded newlines (a traceback) must not read as bare
    SSE control lines, and must not truncate at the first embedded newline."""
    message = "boom\nevent: pwned\nsecond line survives"
    run = _add_local_run_for_flow(db, admin_user(db), _run_log_emitting_flow([message]))

    res = TestClient(app).get(f"/runs/{run.id}/logs")

    assert res.status_code == 200
    body = res.text
    # Every physical line of the message is its own prefixed `data:` line.
    assert "data: boom\n" in body
    assert "data: event: pwned\n" in body
    assert "data: second line survives\n" in body
    # Never a bare, unprefixed "event:" line — that would read as real SSE
    # control syntax and could terminate or corrupt the stream.
    assert "\nevent: pwned\n" not in body


async def test_local_run_logs_stop_on_terminal_app_row_even_if_flow_run_never_settles(
    db: Session,
) -> None:
    """The zombie scenario the heartbeat work catches: a SIGKILLed worker
    leaves its flow run RUNNING in Prefect forever, but the reconcile poller
    still marks the app row terminal off the stale heartbeat. The log
    collector must stop on that alone — agent_resume's log tail blocks a
    resume thread on exactly this call, so a stuck poll here is a
    permanently lost resume."""
    from prefect import flow
    from prefect.client.orchestration import get_client
    from prefect.client.schemas.objects import StateType
    from prefect.states import State

    from pypsa_app.backend.services import run_live

    @flow(name="test-zombie-flow")
    def _zombie_flow() -> None:
        pass

    with get_client(sync_client=True) as client:
        flow_run = client.create_flow_run(_zombie_flow)
    async with get_client() as client:
        await client.set_flow_run_state(
            flow_run.id, State(type=StateType.RUNNING), force=True
        )

    run = _add_local_run_for_flow(db, admin_user(db), flow_run.id)
    run.status = RunStatus.CRASHED
    db.commit()

    start = time.monotonic()
    text = await run_live.prefect_log_text(flow_run.id)
    elapsed = time.monotonic() - start

    assert elapsed < 5.0
    assert text == ""


def _add_hpc_backend(db: Session) -> SnakedispatchBackend:
    b = SnakedispatchBackend(
        name=f"hpc-{uuid.uuid4().hex[:6]}", url="http://hpc.invalid", is_active=True
    )
    db.add(b)
    db.commit()
    return b


def test_hpc_pre_submit_logs_wait_for_the_job_id_then_proxy_snakedispatch(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An HPC run with no job id yet is mid-dispatch, not local: the route
    must not fall into the Prefect-log branch and stay there for the run's
    whole life (the frontend opens this stream once on mount). It waits for
    the wrapper flow's submit call to land, then proxies the real
    Snakedispatch job logs."""
    from pypsa_app.backend.services import run_live

    monkeypatch.setattr(run_live, "HPC_SUBMIT_POLL_INTERVAL", 0.02)

    owner = admin_user(db)
    hpc_backend = _add_hpc_backend(db)
    project = add_pinned_project(db, owner, "https://example.invalid/wf.git")
    run = Run(
        id=uuid.uuid4(),
        user_id=owner.id,
        backend_id=hpc_backend.id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.QUEUED,
    )
    db.add(run)
    db.commit()
    run_id = run.id
    # The launcher is keyed by the run's own id, so a submitted job's id is
    # always ``run_id``.
    job_id = run_id

    class _StubClient:
        def tail(
            self, jid: str, workdir: str, stream: str, offset: int, limit: int = 65536
        ) -> TailResponse:
            assert jid == str(job_id)
            assert workdir == str(project_dir(project))
            assert stream == "console"
            if offset == 0:
                return TailResponse(
                    stream="console",
                    offset=0,
                    next_offset=13,
                    data="hpc log line\n",
                    exited=False,
                )
            return TailResponse(
                stream="console",
                offset=offset,
                next_offset=offset,
                data="",
                exited=True,
            )

    monkeypatch.setattr(
        app.state.backend_registry, "require_backend", lambda _bid: _StubClient()
    )

    def _mark_submitted_soon() -> None:
        time.sleep(0.1)
        with new_session() as s:
            row = s.get(Run, run_id)
            row.git_sha = "a" * 40
            s.commit()

    threading.Thread(target=_mark_submitted_soon, daemon=True).start()

    res = TestClient(app).get(f"/runs/{run_id}/logs", params={"format": "text"})

    assert res.status_code == 200
    assert "hpc log line" in res.text


def test_hpc_logs_sse_yields_the_tailed_lines_and_a_done_event(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SSE branch wraps ``iter_console_lines`` in the same SSE framing as
    a local run's Prefect logs, and still ends with ``event: done``."""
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
        git_sha="a" * 40,
    )
    db.add(run)
    db.commit()
    # The launcher is keyed by the run's own id, so a submitted job's id is
    # always ``run.id``.
    job_id = run.id

    class _StubClient:
        def __init__(self) -> None:
            self._calls = 0

        def tail(
            self, jid: str, workdir: str, stream: str, offset: int, limit: int = 65536
        ) -> TailResponse:
            assert jid == str(job_id)
            assert workdir == str(project_dir(project))
            assert stream == "console"
            self._calls += 1
            if self._calls == 1:
                return TailResponse(
                    stream="console",
                    offset=offset,
                    next_offset=offset + 25,
                    data="hpc line one\nhpc line two\n",
                    exited=False,
                )
            return TailResponse(
                stream="console",
                offset=offset,
                next_offset=offset,
                data="",
                exited=True,
            )

    monkeypatch.setattr(
        app.state.backend_registry, "require_backend", lambda _bid: _StubClient()
    )

    res = TestClient(app).get(f"/runs/{run.id}/logs")

    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/event-stream")
    body = res.text
    assert "data: hpc line one\n\n" in body
    assert "data: hpc line two\n\n" in body
    assert body.endswith("event: done\ndata: \n\n")


def test_hpc_submit_failure_falls_back_to_the_wrapper_flows_own_logs(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A submit-time failure settles the row terminal without ever getting a
    job id. The route must serve the wrapper flow's own Prefect logs (which
    carry the failure) rather than waiting on a job id that will never come."""
    from pypsa_app.backend.services import run_live

    monkeypatch.setattr(run_live, "HPC_SUBMIT_POLL_INTERVAL", 0.02)
    owner = admin_user(db)
    hpc_backend = _add_hpc_backend(db)
    flow_run_id = _run_log_emitting_flow(["submit failed: backend unreachable"])
    run = Run(
        id=flow_run_id,
        user_id=owner.id,
        backend_id=hpc_backend.id,
        workflow="pypsa-eur",
        status=RunStatus.FAILED,
    )
    db.add(run)
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}/logs", params={"format": "text"})

    assert res.status_code == 200
    assert "submit failed: backend unreachable" in res.text


def _new_local_flow_run_id() -> uuid.UUID:
    """A fresh Prefect flow run, left unexecuted so its state stays non-terminal."""
    from prefect.client.orchestration import get_client

    with get_client(sync_client=True) as client:
        flow_run = client.create_flow_run(run_workflow_local_flow)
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


_SNKMT_SCHEMA = """
CREATE TABLE workflows (
    id TEXT PRIMARY KEY, snakefile TEXT, started_at TEXT, end_time TEXT,
    status TEXT, command_line TEXT, dryrun INTEGER, rulegraph_data TEXT,
    total_job_count INTEGER, jobs_finished INTEGER
);
CREATE TABLE rules (
    id INTEGER PRIMARY KEY, name TEXT, workflow_id TEXT,
    total_job_count INTEGER, jobs_finished INTEGER
);
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY, snakemake_id INTEGER, workflow_id TEXT,
    rule_id INTEGER, wildcards TEXT, resources TEXT, shellcmd TEXT,
    threads INTEGER, priority REAL, status TEXT, started_at TEXT,
    end_time TEXT, group_id TEXT
);
CREATE TABLE files (
    id INTEGER PRIMARY KEY, path TEXT, file_type TEXT, job_id INTEGER
);
CREATE TABLE errors (
    id INTEGER PRIMARY KEY, timestamp TEXT, exception TEXT, location TEXT,
    traceback TEXT, file TEXT, line INTEGER, rule_id INTEGER, workflow_id TEXT
);
"""
_SNKMT_WORKFLOW_ID = "wf-test"


def _write_snkmt_fixture_db(
    project: Project, total: int = 1, finished: int = 1
) -> None:
    """Drop a small snkmt.db, matching the schema snakemake-logger-plugin-snkmt
    writes, with one rule, one job, one file, and one error."""
    db_path = snkmt_db_path(project)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.executescript(_SNKMT_SCHEMA)
    rulegraph = json.dumps({"nodes": ["rule_a"], "edges": []})
    conn.execute(
        "INSERT INTO workflows VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            _SNKMT_WORKFLOW_ID,
            "Snakefile",
            "2025-06-01T10:00:00",
            None,
            "running",
            "snakemake",
            0,
            rulegraph,
            total,
            finished,
        ),
    )
    conn.execute(
        "INSERT INTO rules VALUES (?,?,?,?,?)",
        (1, "rule_a", _SNKMT_WORKFLOW_ID, 1, 1),
    )
    conn.execute(
        "INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            1,
            0,
            _SNKMT_WORKFLOW_ID,
            1,
            None,
            None,
            "echo hello",
            1,
            0.0,
            "finished",
            "2025-06-01T10:00:05",
            "2025-06-01T10:05:00",
            None,
        ),
    )
    conn.execute(
        "INSERT INTO files VALUES (?,?,?,?)",
        (1, "results/out.txt", "OUTPUT", 1),
    )
    conn.execute(
        "INSERT INTO errors VALUES (?,?,?,?,?,?,?,?,?)",
        (
            1,
            "2025-06-01T10:04:00",
            "boom",
            None,
            "Traceback ...",
            "Snakefile",
            10,
            1,
            _SNKMT_WORKFLOW_ID,
        ),
    )
    conn.commit()
    conn.close()


def test_local_run_workflow_tab_returns_dag_and_rules_from_fixture_db(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner, Visibility.PRIVATE)
    run = Run(
        id=uuid.uuid4(),
        user_id=owner.id,
        backend_id=add_local_backend(db).id,
        project_id=project.id,
        workflow="local-run",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()
    _write_snkmt_fixture_db(project)

    res = TestClient(app).get(f"/runs/{run.id}/workflow")

    assert res.status_code == 200
    body = res.json()
    assert body["workflow_id"] == _SNKMT_WORKFLOW_ID
    assert [r["name"] for r in body["rules"]] == ["rule_a"]
    assert body["rules"][0]["jobs"][0]["shellcmd"] == "echo hello"
    assert body["rules"][0]["jobs"][0]["files"] == [
        {"path": "results/out.txt", "file_type": "OUTPUT"}
    ]
    assert body["rulegraph"]["nodes"] == ["rule_a"]
    assert body["errors"][0]["exception"] == "boom"


def test_local_run_workflow_tab_404_without_a_db(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner, Visibility.PRIVATE)
    run = add_run(db, owner)
    run.project_id = project.id
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}/workflow")

    assert res.status_code == 404
    assert res.json()["detail"] == "Workflow data not available for this run"


def test_hpc_run_workflow_tab_404s_always(app: FastAPI, db: Session) -> None:
    """The stateless launcher carries no DAG/rules data, so an HPC run's
    workflow tab 404s unconditionally, no snkmt substitute to fall back to."""
    owner = admin_user(db)
    hpc_backend = _add_hpc_backend(db)
    project = add_pinned_project(db, owner, "https://example.invalid/wf.git")
    run = Run(
        id=uuid.uuid4(),
        user_id=owner.id,
        backend_id=hpc_backend.id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}/workflow")

    assert res.status_code == 404
    assert res.json()["detail"] == "Workflow data not available for this run"


def test_get_run_refreshes_job_counts_for_a_running_local_run(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    add_local_backend(db)
    project = add_project(db, owner, Visibility.PRIVATE)
    run = add_run(db, owner, workflow="local-run")
    run.project_id = project.id
    run.status = RunStatus.RUNNING
    db.commit()
    _write_snkmt_fixture_db(project, total=5, finished=2)

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["total_job_count"] == 5
    assert body["jobs_finished"] == 2


def test_get_run_does_not_paint_a_queued_row_with_a_previous_runs_counts(
    app: FastAPI, db: Session
) -> None:
    """A project's snkmt db belongs to whichever run wrote it last.

    A freshly QUEUED run (no started_at yet) hasn't reset that db, so a
    concurrent read must not attribute its predecessor's counts to it.
    """
    owner = admin_user(db)
    project = add_project(db, owner, Visibility.PRIVATE)
    run = add_run(db, owner, workflow="local-run")
    run.project_id = project.id
    run.status = RunStatus.QUEUED
    db.commit()
    # Left behind by a previous run on the same project.
    _write_snkmt_fixture_db(project, total=5, finished=2)

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["total_job_count"] is None
    assert body["jobs_finished"] is None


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
