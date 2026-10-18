"""The run routes end-to-end, on the same 401/403/404 ladder as networks and reports.

A run lives in a project and follows the project's role, VIEWER reads, EDITOR
cancels, deletes and creates. A caller with no role on the project gets 404
rather than 403, so ids cannot be probed, and a role that exists but ranks too
low gets 403. Runs are seeded in a terminal status so the detail route does
not try to sync from a backend that does not exist in a test.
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
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import (
    AgentSession,
    BackendType,
    ComputeBackendRow,
    MonitorKind,
    Project,
    ProjectRole,
    Run,
    RunJob,
    RunJobCache,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
    User,
    UserStatus,
)
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.runs import backend_registry as backend_registry_module
from pypsa_app.backend.services.runs import dispatch, logs, storage
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks import run_flow
from runner.models import JobCreate, JobStatusResponse
from tests.helpers.compute import FakeComputeBackend, install_fake_backend
from tests.helpers.git import git, mark_checkout
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    anonymous,
    authenticate_as,
)

pytestmark = pytest.mark.prefect

JSON = {"Accept": "application/json"}


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((runs_router, "/runs"))


def backend(db: Session) -> ComputeBackendRow:
    """One shared backend row: RunSummary serializes it as required."""
    existing = db.scalar(select(ComputeBackendRow))
    if existing:
        return existing
    b = ComputeBackendRow(name="local", type=BackendType.SLURM_SSH)
    db.add(b)
    db.commit()
    return b


def add_run(
    db: Session,
    project: Project,
    *,
    workflow: str = "pypsa-eur",
    status: RunStatus = RunStatus.COMPLETED,
) -> Run:
    run = Run(
        id=uuid.uuid4(),
        backend_id=backend(db).id,
        project_id=project.id,
        workflow=workflow,
        status=status,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


# ---------------------------------------------------------------------------
# Role matrix
# ---------------------------------------------------------------------------


def test_viewer_reads_the_run(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    run = add_run(db, project)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    assert res.json()["effective_role"] == "viewer"


def test_viewer_reads_run_jobs_config_logs_and_outputs(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    run = add_run(db, project)
    run.config_snapshot = "run:\n  name: test\n"
    db.commit()
    storage.append_console(run.id, "line one\n")
    output_path = project_dir(project) / "results" / "out.csv"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("a,b\n1,2\n")
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)
    client = TestClient(app)

    logs = client.get(f"/runs/{run.id}/logs", params={"format": "text"})

    assert client.get(f"/runs/{run.id}/jobs").status_code == 200
    assert client.get(f"/runs/{run.id}/config").status_code == 200
    assert logs.status_code == 200
    assert client.get(f"/runs/{run.id}/outputs/results/out.csv").status_code == 200


def test_viewer_is_403_on_cancel(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    run = add_run(db, project, status=RunStatus.RUNNING)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).post(f"/runs/{run.id}/cancel")

    assert res.status_code == 403


def test_viewer_is_403_on_delete(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    run = add_run(db, project)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).delete(f"/runs/{run.id}")

    assert res.status_code == 403


def test_editor_cancels_the_run(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    run = add_run(db, project, status=RunStatus.RUNNING)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = TestClient(app).post(f"/runs/{run.id}/cancel")

    assert res.status_code == 200
    db.refresh(run)
    assert run.status == RunStatus.CANCELLED


def test_editor_deletes_the_run(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    run = add_run(db, project)
    run_id = run.id
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = TestClient(app).delete(f"/runs/{run_id}")

    assert res.status_code == 200
    with new_session() as fresh:
        assert fresh.get(Run, run_id) is None


def test_stranger_is_404_on_read_cancel_and_delete(app: FastAPI, db: Session) -> None:
    project = add_project(db, add_user(db))
    run = add_run(db, project)
    authenticate_as(app, add_user(db))
    client = TestClient(app)

    assert client.get(f"/runs/{run.id}").status_code == 404
    assert client.post(f"/runs/{run.id}/cancel").status_code == 404
    assert client.delete(f"/runs/{run.id}").status_code == 404


def test_unknown_run_is_404(app: FastAPI) -> None:
    res = TestClient(app).get(f"/runs/{uuid.uuid4()}")

    assert res.status_code == 404


def test_stranger_reads_a_run_in_an_instance_visible_project(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, add_user(db), instance_visible=True)
    run = add_run(db, project)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    assert res.json()["effective_role"] == "viewer"


def test_patch_route_is_gone(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)

    res = TestClient(app).patch(f"/runs/{run.id}", json={"project_id": str(project.id)})

    assert res.status_code in (404, 405)


def test_anonymous_gets_401(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    anonymous(app)
    client = TestClient(app)

    assert client.get("/runs/").status_code == 401
    assert client.get(f"/runs/{run.id}").status_code == 401


def test_pending_user_gets_403(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db, status=UserStatus.PENDING))

    res = TestClient(app).get("/runs/")

    assert res.status_code == 403


# ---------------------------------------------------------------------------
# Detail payload
# ---------------------------------------------------------------------------


def test_list_runs_shape(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)

    res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    body = res.json()
    assert [r["id"] for r in body["data"]] == [str(run.id)]
    assert body["meta"]["total"] == 1
    assert body["meta"]["statuses"] == ["COMPLETED"]
    assert body["meta"]["workflows"] == ["pypsa-eur"]


def test_get_own_run(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["id"] == str(run.id)
    assert body["status"] == "COMPLETED"
    assert "owner" not in body
    assert body["backend"]["name"] == "local"
    assert "networks" not in body


def test_get_own_run_carries_exit_code(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    run.exit_code = 0
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    assert res.json()["exit_code"] == 0


def test_get_run_status_reason_is_null_for_a_fresh_run(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    assert res.json()["status_reason"] is None


def test_get_run_and_list_row_carry_telemetry_missing(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    fresh = add_run(db, project)
    flagged = add_run(db, project)
    flagged.telemetry_missing = True
    db.commit()
    client = TestClient(app)

    assert client.get(f"/runs/{fresh.id}").json()["telemetry_missing"] is None
    assert client.get(f"/runs/{flagged.id}").json()["telemetry_missing"] is True
    rows = {r["id"]: r for r in client.get("/runs/").json()["data"]}
    assert rows[str(fresh.id)]["telemetry_missing"] is None
    assert rows[str(flagged.id)]["telemetry_missing"] is True


def test_get_run_carries_stored_status_reason(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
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
    project = add_project(db, owner)
    session = AgentSession(user_id=owner.id, project_id=project.id)
    db.add(session)
    db.commit()
    agent_run = add_run(db, project)
    agent_run.agent_session_id = session.id
    db.commit()
    manual_run = add_run(db, project)

    client = TestClient(app)
    detail = client.get(f"/runs/{agent_run.id}").json()
    assert detail["agent_session_id"] == str(session.id)

    data = client.get("/runs/").json()["data"]
    listed = {r["id"]: r["agent_session_id"] for r in data}
    assert listed[str(agent_run.id)] == str(session.id)
    assert listed[str(manual_run.id)] is None


def _arm_monitor(db: Session, user: User, project: Project, run: Run) -> None:
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="run",
        message="watching the run",
    )


def test_list_shows_monitored_true_for_the_caller_with_an_armed_monitor(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    run = add_run(db, project)
    _arm_monitor(db, owner, project, run)

    res = TestClient(app).get("/runs/")

    listed = {r["id"]: r["monitored"] for r in res.json()["data"]}
    assert listed[str(run.id)] is True


def test_list_shows_monitored_false_for_a_different_member(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    run = add_run(db, project)
    _arm_monitor(db, owner, project, run)
    other = add_user(db)
    add_member(db, project, other)
    authenticate_as(app, other)

    res = TestClient(app).get("/runs/")

    listed = {r["id"]: r["monitored"] for r in res.json()["data"]}
    assert listed[str(run.id)] is False


def test_get_run_monitored_matches_the_list_value(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    run = add_run(db, project)
    _arm_monitor(db, owner, project, run)

    client = TestClient(app)
    detail = client.get(f"/runs/{run.id}").json()
    listed = {r["id"]: r["monitored"] for r in client.get("/runs/").json()["data"]}

    assert detail["monitored"] is True
    assert listed[str(run.id)] is True


def _add_hpc_backend(db: Session) -> ComputeBackendRow:
    b = ComputeBackendRow(
        name=f"hpc-{uuid.uuid4().hex[:6]}",
        type=BackendType.SLURM_SSH,
        is_active=True,
    )
    db.add(b)
    db.commit()
    return b


def add_pinned_project(db: Session, owner: User, workflow_url: str) -> Project:
    """A provisioned project pinned to ``workflow_url``, with a marker clone on disk.

    Only ``has_workflow``'s presence check needs satisfying here, not a
    real git repository — the flow's own git operations on this empty ``.git``
    are exactly what makes the FAILED-fast tests below fail fast.
    """
    project = Project(name="p", workflow_url=workflow_url, workflow_sha="a" * 40)
    db.add(project)
    db.commit()
    mark_checkout(project_dir(project))
    return project


def test_get_run_for_an_inflight_hpc_run_returns_the_row_without_touching_the_client(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Status is the wrapper flow's/poller's job, and progress now comes off
    that same flow's own monitor tick (``tasks/run_flow.py``), not a live read
    here. GET must never touch the backend for an HPC run."""
    owner = admin_user(db)
    hpc_backend = _add_hpc_backend(db)
    project = add_pinned_project(db, owner, "https://example.invalid/wf.git")
    run = Run(
        id=uuid.uuid4(),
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
        msg = "get_run must not touch the backend for an HPC run"
        raise AssertionError(msg)

    monkeypatch.setattr(app.state.backend_registry, "get_backend", _boom)
    monkeypatch.setattr(app.state.backend_registry, "require_backend", _boom)

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "RUNNING"
    assert body["total_job_count"] == 9
    assert body["jobs_finished"] == 4


def test_invalid_filter_q_is_422(app: FastAPI) -> None:
    res = TestClient(app).get("/runs/", params={"filter_q": "not json"})

    assert res.status_code == 422


def test_disallowed_sort_by_is_422(app: FastAPI) -> None:
    res = TestClient(app).get("/runs/", params={"sort_by": "bogus"})

    assert res.status_code == 422
    assert "Cannot sort by" in res.json()["detail"]


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------


def test_list_shows_member_and_instance_visible_projects_only(
    app: FastAPI, db: Session
) -> None:
    caller = add_user(db)
    member_project = add_project(db, add_user(db), name="member")
    add_member(db, member_project, caller, ProjectRole.VIEWER)
    add_run(db, member_project, workflow="mine")
    open_project = add_project(db, add_user(db), instance_visible=True, name="open")
    add_run(db, open_project, workflow="open-run")
    private_project = add_project(db, add_user(db), name="private")
    add_run(db, private_project, workflow="hidden")
    authenticate_as(app, caller)

    res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    body = res.json()
    assert {r["workflow"] for r in body["data"]} == {"mine", "open-run"}
    # The filter dropdowns are scoped by the same predicate as the rows.
    assert set(body["meta"]["workflows"]) == {"mine", "open-run"}


def test_admin_ordinary_list_is_the_same_as_a_members(
    app: FastAPI, db: Session
) -> None:
    """The ordinary list has no admin bypass, a private project stays hidden
    even from an admin who is not a member of it."""
    add_run(db, add_project(db, add_user(db), name="private"), workflow="hidden")

    res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    assert res.json()["data"] == []


def test_list_meta_carries_no_owners_facet(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    add_run(db, add_project(db, owner), workflow="mine")

    res = TestClient(app).get("/runs/")

    assert "owners" not in res.json()["meta"]


def test_list_filters_by_project(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    inside = add_run(db, project, workflow="inside")
    add_run(db, add_project(db, owner, name="other"), workflow="elsewhere")

    res = TestClient(app).get(
        "/runs/",
        params={
            "filter_q": f'{{"type":"in","field":"project","values":["{project.id}"]}}'
        },
    )

    assert [r["workflow"] for r in res.json()["data"]] == [inside.workflow]


def test_list_does_not_query_jobs_or_networks_per_row(
    app: FastAPI, db: Session
) -> None:
    """``RunListResponse.data`` is ``RunSummary``, which never serializes jobs,
    so a run with many job rows must not cost the list an extra per-row query."""
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    for i in range(20):
        db.add(
            RunJob(
                run_id=run.id,
                snakemake_job_id=i,
                rule="solve_network",
                status=RunJobStatus.COMPLETED,
            )
        )
    db.commit()

    statements: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany) -> None:
        statements.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        res = TestClient(app).get("/runs/")
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert res.status_code == 200
    assert [r["id"] for r in res.json()["data"]] == [str(run.id)]
    assert not any("run_jobs" in s for s in statements)


def test_user_without_backends_sees_an_empty_list(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/runs/backends")

    assert res.status_code == 200
    assert res.json() == []


# --- local-backend creation: dispatches the run flow ----------------------


def add_local_backend(app: FastAPI, db: Session) -> ComputeBackendRow:
    b = ComputeBackendRow(name="local", type=BackendType.LOCAL, is_active=True)
    db.add(b)
    db.commit()
    app.state.backend_registry.register(b)
    return b


def add_allowlist_row(db: Session, backend: ComputeBackendRow, user: User) -> None:
    backend.allowlist_users.append(user)
    db.commit()


# --- backend allowlist: open by default, restricted once a row exists -----


def test_member_sees_and_uses_an_unrestricted_backend(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    backend = add_local_backend(app, db)
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    member = add_user(db)
    add_member(db, project, member, ProjectRole.EDITOR)
    authenticate_as(app, member)
    client = TestClient(app)

    listing = client.get("/runs/backends")
    assert listing.status_code == 200
    assert [b["id"] for b in listing.json()] == [str(backend.id)]

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})
    assert res.status_code == 201, res.text


def test_allowlisting_another_user_restricts_the_backend(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """A second, unrestricted backend keeps ``available`` non-empty, so the
    request lands on the specific-backend 403 branch rather than the
    no-backends-at-all 503."""
    backend = add_local_backend(app, db)
    _add_hpc_backend(db)
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    member = add_user(db)
    other = add_user(db)
    add_member(db, project, member, ProjectRole.EDITOR)
    add_allowlist_row(db, backend, other)
    authenticate_as(app, member)
    client = TestClient(app)

    listing = client.get("/runs/backends")
    assert listing.status_code == 200
    assert backend.id not in {uuid.UUID(b["id"]) for b in listing.json()}

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )
    assert res.status_code == 403
    assert res.json()["detail"] == "You don't have access to the requested backend"


def test_member_on_the_allowlist_sees_and_uses_the_backend(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    backend = add_local_backend(app, db)
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    member = add_user(db)
    add_member(db, project, member, ProjectRole.EDITOR)
    add_allowlist_row(db, backend, member)
    authenticate_as(app, member)
    client = TestClient(app)

    listing = client.get("/runs/backends")
    assert [b["id"] for b in listing.json()] == [str(backend.id)]

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )
    assert res.status_code == 201, res.text


def test_admin_uses_a_restricted_backend_without_being_allowlisted(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    backend = add_local_backend(app, db)
    other = add_user(db)
    add_allowlist_row(db, backend, other)
    admin = admin_user(db)
    project = add_pinned_project(db, admin, str(tmp_path / "no-such-origin"))
    authenticate_as(app, admin)
    client = TestClient(app)

    listing = client.get("/runs/backends")
    assert [b["id"] for b in listing.json()] == [str(backend.id)]

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )
    assert res.status_code == 201, res.text


def test_create_with_two_non_local_backends_and_no_pick_is_400(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _add_hpc_backend(db)
    _add_hpc_backend(db)
    admin = admin_user(db)
    project = add_pinned_project(db, admin, str(tmp_path / "no-such-origin"))
    authenticate_as(app, admin)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 400
    assert (
        res.json()["detail"]
        == "A backend is required when multiple backends are available"
    )


def test_inactive_backend_stays_hidden_regardless_of_allowlist(
    app: FastAPI, db: Session
) -> None:
    backend = ComputeBackendRow(name="off", type=BackendType.SLURM_SSH, is_active=False)
    db.add(backend)
    db.commit()
    member = add_user(db)
    add_allowlist_row(db, backend, member)

    authenticate_as(app, member)
    member_listing = TestClient(app).get("/runs/backends")
    assert member_listing.json() == []

    authenticate_as(app, admin_user(db))
    admin_listing = TestClient(app).get("/runs/backends")
    assert admin_listing.json() == []


def test_create_by_viewer_is_403(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    add_local_backend(app, db)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 403


def test_create_by_editor_succeeds(app: FastAPI, db: Session, tmp_path: Path) -> None:
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    add_local_backend(app, db)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 201, res.text
    assert res.json()["effective_role"] == "editor"


def test_create_stores_and_echoes_pull(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    add_local_backend(app, db)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "pull": ["results/**", "logs/**"]},
    )

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["pull"] == ["results/**", "logs/**"]

    with new_session() as session:
        row = session.get(Run, uuid.UUID(body["id"]))
        assert row is not None
        assert row.pull == ["results/**", "logs/**"]


def test_create_with_a_callback_host_outside_the_allowed_domains_is_422(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "callback_url_allowed_domains", "example.com")
    owner = admin_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    add_local_backend(app, db)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "callback_url": "https://evil.test/x"},
    )

    assert res.status_code == 422
    assert res.json()["detail"] == (
        "callback_url host 'evil.test' is not in the allowed domains"
    )
    assert db.scalar(select(Run)) is None


def test_create_with_a_callback_while_callbacks_are_disabled_is_422(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "callback_url_allowed_domains", "")
    owner = admin_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    add_local_backend(app, db)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "callback_url": "https://example.com/x"},
    )

    assert res.status_code == 422
    assert res.json()["detail"] == "Callbacks are not enabled on this server"


def test_the_run_detail_redacts_the_callback_url(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    run.callback_url = "https://hooks.example.com/secret/token?k=v"
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    assert res.json()["callback_url"] == "https://hooks.example.com/***"


def _layout_project(
    app: FastAPI, db: Session, tmp_path: Path, layout: str | None
) -> tuple[Project, TestClient]:
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    if layout is not None:
        (project_dir(project) / "pypsa-app.yaml").write_text(layout)
    add_local_backend(app, db)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)
    return project, TestClient(app)


def _stored_run(run_id: str) -> Run:
    with new_session() as session:
        row = session.get(Run, uuid.UUID(run_id))
        assert row is not None
        session.expunge(row)
        return row


def test_create_stores_the_workflows_declared_layout(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, client = _layout_project(
        app, db, tmp_path, "pull: [results/**]\nkeep: [/resources/]\n"
    )

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["pull"] == ["results/**"]
    assert body["keep"] == ["/resources/"]
    row = _stored_run(body["id"])
    assert row.pull == ["results/**"]
    assert row.keep == ["/resources/"]


def test_request_pull_overrides_the_file_but_keep_still_comes_from_it(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, client = _layout_project(
        app, db, tmp_path, "pull: [results/**]\nkeep: [/resources/]\n"
    )

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "pull": ["logs/**"]},
    )

    assert res.status_code == 201, res.text
    assert res.json()["pull"] == ["logs/**"]
    assert res.json()["keep"] == ["/resources/"]


def test_create_without_a_layout_file_pulls_everything_and_keeps_nothing(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, client = _layout_project(app, db, tmp_path, None)

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})

    assert res.status_code == 201, res.text
    assert res.json()["pull"] is None
    assert res.json()["keep"] == []
    assert _stored_run(res.json()["id"]).pull is None


@pytest.mark.parametrize(
    ("layout", "fragment"),
    [
        ("pull: [unclosed", "not valid YAML"),
        ("pul: [a]\n", "unknown key 'pul'"),
        ("keep: results\n", "'keep' must be a list of strings"),
    ],
)
def test_malformed_layout_is_422_and_leaves_no_run_behind(
    app: FastAPI, db: Session, tmp_path: Path, layout: str, fragment: str
) -> None:
    project, client = _layout_project(app, db, tmp_path, layout)

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})

    assert res.status_code == 422, res.text
    assert res.json()["detail"].startswith("pypsa-app.yaml")
    assert fragment in res.json()["detail"]
    assert str(tmp_path) not in res.json()["detail"]
    db.expire_all()
    assert db.scalars(select(Run).where(Run.project_id == project.id)).all() == []


@pytest.mark.parametrize(
    ("args", "named"),
    [
        (["--unlock"], ["--unlock"]),
        (["-n"], ["--dry-run"]),
        (["-pn"], ["--dry-run"]),
        (["--profile", "x"], ["--profile", "compute backend"]),
        (["--configfile", "x.yaml"], ["--configfile", "set by the run request"]),
    ],
)
def test_refused_snakemake_arg_is_422_and_leaves_no_run_behind(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    named: list[str],
) -> None:
    project, client = _layout_project(app, db, tmp_path, "pull: []\n")
    submitted: list[object] = []

    async def spy(*args: object, **kwargs: object) -> None:
        submitted.append(args)

    monkeypatch.setattr(dispatch, "arun_deployment", spy)

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "snakemake_args": args},
    )

    assert res.status_code == 422, res.text
    for fragment in named:
        assert fragment in res.json()["detail"]
    assert submitted == []
    db.expire_all()
    assert db.scalars(select(Run).where(Run.project_id == project.id)).all() == []


@pytest.mark.parametrize(
    "args",
    [
        ["--set-resources", "a:mem=1", "--set-resources", "b:mem=2"],
        ["--cores", "2", "--forceall"],
        ["--config", "a=1", "--cores", "4"],
    ],
)
def test_allowed_snakemake_args_are_accepted_and_stored_raw(
    app: FastAPI, db: Session, tmp_path: Path, args: list[str]
) -> None:
    project, client = _layout_project(app, db, tmp_path, "pull: []\n")

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "snakemake_args": args},
    )

    assert res.status_code == 201, res.text
    assert _stored_run(res.json()["id"]).snakemake_args == args


def test_create_in_unknown_project_is_404(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(uuid.uuid4())}
    )

    assert res.status_code == 404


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
    add_local_backend(app, db)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["status"] == "QUEUED"
    assert body["effective_role"] == "owner"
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
    add_local_backend(app, db)

    async def _not_found(*args: object, **kwargs: object) -> None:
        raise ObjectNotFound(Exception("no deployment"))

    monkeypatch.setattr(dispatch, "arun_deployment", _not_found)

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
    add_local_backend(app, db)

    async def _unreachable(*args: object, **kwargs: object) -> None:
        raise httpx.ConnectError("All connection attempts failed")

    monkeypatch.setattr(dispatch, "arun_deployment", _unreachable)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 503
    assert "starting up" in res.json()["detail"]


# --- a backend with no registered adapter refuses at request time --------


def add_slurm_ssh_backend(db: Session) -> ComputeBackendRow:
    """An active row added straight to the DB, bypassing ``sync_backends`` and
    the lifespan's ``BackendRegistry.load``: the app's registry, built once at
    startup, never sees it. A row synced from a declared backends-file entry
    registers a real ``SlurmSshComputeBackend`` and works; one whose name is
    undeclared raises ``ComputeError(500)`` at register time. This helper
    exercises neither path, only the simpler "never registered at all" gap a
    run request against an unknown backend id hits either way.
    """
    b = ComputeBackendRow(name="cluster", type=BackendType.SLURM_SSH, is_active=True)
    db.add(b)
    db.commit()
    return b


def test_create_on_a_backend_with_no_registered_adapter_is_503(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    owner = admin_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    backend = add_slurm_ssh_backend(db)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )

    assert res.status_code == 503
    assert res.json()["detail"] == "Run backend is not available"
    with new_session() as session:
        row = session.scalar(select(Run).where(Run.backend_id == backend.id))
        assert row is None


# --- HPC-backend creation: dispatches the run flow -----------------------


def add_hpc_backend(app: FastAPI, db: Session, name: str = "hpc") -> ComputeBackendRow:
    """Registers through the live registry, so `compute_backend_for` must
    already be patched (`backend_registry_module`, not just `run_flow`'s own
    import of it) by the time a caller reaches this."""
    b = ComputeBackendRow(name=name, type=BackendType.SLURM_SSH, is_active=True)
    db.add(b)
    db.commit()
    app.state.backend_registry.register(b)
    return b


def test_hpc_run_creation_returns_queued_with_the_flow_run_id(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row's id is the wrapper flow's own run id, same shape as the local
    path; only the flow itself later fills in ``git_sha``, the backend's own
    "a job exists" signal, once it submits. Blocks the stub client inside
    ``create`` so the assertion on the freshly created row cannot race the
    flow's own background thread.
    """
    owner = admin_user(db)
    workflow = "https://example.invalid/wf.git"
    project = add_pinned_project(db, owner, workflow)
    submitted = threading.Event()
    release = threading.Event()

    class _BlockingClient(FakeComputeBackend):
        """`FakeComputeBackend`, blocking `create` on `release` after
        signalling `submitted`, so the assertion on the freshly created row
        cannot race the flow's own background thread.
        """

        def create(
            self, job_id: str, spec: JobCreate, keep: list[str]
        ) -> JobStatusResponse:
            submitted.set()
            release.wait(timeout=5)
            return super().create(job_id, spec, keep)

    blocking_client = _BlockingClient(
        statuses=[
            JobStatusResponse(job_id="", state="exited", exit_code=0, git_sha="a" * 40)
        ],
        health_response=None,
    )
    monkeypatch.setattr(run_flow, "compute_backend_for", lambda _b: blocking_client)
    # This row is not the local sentinel, so register() resolves it through
    # `backend_registry_module`'s own import, and that is patched too, ahead
    # of `add_hpc_backend`'s own registration call below.
    monkeypatch.setattr(
        backend_registry_module, "compute_backend_for", lambda _b: blocking_client
    )
    backend = add_hpc_backend(app, db)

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
    # The backend is keyed by whatever job id the caller picks, so the
    # wrapper flow submits under the run's own id.
    assert row.git_sha == "a" * 40


# --- error/failed_job, app-side logs, jobs, cancel, delete ---------------


def test_get_run_carries_error_and_failed_job_for_a_run_with_a_failed_job_row(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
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
    project = add_project(db, admin_user(db))
    run = add_run(db, project)

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["error"] is None
    assert body["failed_job"] is None


def test_get_run_jobs_returns_rows_aggregates_and_rulegraph(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    run.rulegraph = {"nodes": ["solve_network"]}
    db.commit()
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="solve_network",
            status=RunJobStatus.COMPLETED,
            wall_seconds=1.5,
            cache=RunJobCache.HIT,
            reason="Rule solve_network",
        )
    )
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=2,
            rule="solve_network",
            status=RunJobStatus.FAILED,
            cache=RunJobCache.STORED,
        )
    )
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}/jobs")

    assert res.status_code == 200
    body = res.json()
    assert [j["snakemake_job_id"] for j in body["jobs"]] == [1, 2]
    assert body["jobs"][0]["cache"] == "HIT"
    assert body["jobs"][0]["reason"] == "Rule solve_network"
    assert body["jobs"][1]["cache"] == "STORED"
    assert body["jobs"][1]["reason"] is None
    assert len(body["rules"]) == 1
    assert body["rules"][0]["rule"] == "solve_network"
    assert body["rules"][0]["jobs"] == 2
    assert body["rules"][0]["completed"] == 1
    assert body["rules"][0]["failed"] == 1
    assert body["rules"][0]["cached"] == 1
    assert body["rulegraph"] == {"nodes": ["solve_network"]}


def test_get_run_jobs_404s_for_a_strangers_run(app: FastAPI, db: Session) -> None:
    project = add_project(db, add_user(db))
    run = add_run(db, project)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/runs/{run.id}/jobs")

    assert res.status_code == 404


def test_run_logs_sse_yields_one_frame_per_line_and_ends_done_on_terminal_row(
    app: FastAPI, db: Session
) -> None:
    """No backend, no Prefect, no job id: only the app-side console log and
    the row's own (already-terminal) status."""
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    storage.append_console(run.id, "line one\nline two\n")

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
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    storage.append_console(run.id, "line one\nline two\n")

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
    monkeypatch.setattr(logs, "LOG_POLL_INTERVAL", 0.01)
    project = add_project(db, admin_user(db))
    run = add_run(db, project, status=RunStatus.RUNNING)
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


def add_non_terminal_local_run(app: FastAPI, db: Session, project: Project) -> Run:
    """A RUNNING run backed by a real, never-executed flow run."""
    run = Run(
        id=_new_local_flow_run_id(),
        backend_id=add_local_backend(app, db).id,
        project_id=project.id,
        workflow="https://example.invalid/wf",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()
    return run


def test_local_run_cancel_marks_row_cancelled(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_non_terminal_local_run(app, db, project)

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

    project = add_project(db, admin_user(db))
    run = add_non_terminal_local_run(app, db, project)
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
    from pypsa_app.backend.services.runs import callback as callback_module

    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        callback_module, "_post", lambda url, payload: calls.append((url, payload))
    )
    project = add_project(db, admin_user(db))
    b = _add_hpc_backend(db)
    fake = install_fake_backend(
        monkeypatch,
        FakeComputeBackend(statuses=[JobStatusResponse(job_id="x", state="running")]),
    )
    app.state.backend_registry.register(b)
    run = Run(
        id=uuid.uuid4(),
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
    project = add_project(db, admin_user(db))
    b = _add_hpc_backend(db)
    fake = install_fake_backend(
        monkeypatch,
        FakeComputeBackend(
            statuses=[JobStatusResponse(job_id="x", state="exited", exit_code=0)]
        ),
    )
    app.state.backend_registry.register(b)
    run = Run(
        id=uuid.uuid4(),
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
    storage.append_console(run_id, "hello\n")
    storage_dir = storage.run_dir(run_id)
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
    from pypsa_app.backend.services.runs import control

    calls: list[uuid.UUID] = []

    async def _fake_cancel(run_id: uuid.UUID) -> None:
        calls.append(run_id)

    monkeypatch.setattr(control, "cancel_prefect_run", _fake_cancel)
    project = add_project(db, admin_user(db))
    run = add_run(db, project)  # COMPLETED by default: terminal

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
    project = Project(name=path.name, path=str(path), workflow_sha="pinned")
    db.add(project)
    db.commit()
    return project


def remote_backend(app: FastAPI, db: Session) -> ComputeBackendRow:
    """Registers through the live registry, so a caller must already have
    patched `backend_registry_module.compute_backend_for` (this row is not
    the local sentinel, and no backends file declares it)."""
    b = ComputeBackendRow(name="cluster", type=BackendType.SLURM_SSH)
    db.add(b)
    db.commit()
    app.state.backend_registry.register(b)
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
    add_local_backend(app, db)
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
    add_local_backend(app, db)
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


def test_registered_project_runs_on_a_remote_backend(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The checkout is pushed to the cluster and results pulled back into it."""
    monkeypatch.setattr(
        backend_registry_module,
        "compute_backend_for",
        lambda _row: FakeComputeBackend(),
    )
    backend = remote_backend(app, db)
    repo = tmp_path / "study"
    project = registered_project(db, admin_user(db), repo)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )

    assert res.status_code == 201, res.text
    assert res.json()["workflow"] == str(repo)
    row = db.get(Run, uuid.UUID(res.json()["id"]))
    assert row is not None
    assert row.backend_id == backend.id


def test_registered_project_still_honours_the_backend_allowlist(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        backend_registry_module,
        "compute_backend_for",
        lambda _row: FakeComputeBackend(),
    )
    add_local_backend(app, db)
    backend = remote_backend(app, db)
    project = registered_project(db, admin_user(db), tmp_path / "study")
    member = add_user(db)
    add_member(db, project, member, ProjectRole.EDITOR)
    add_allowlist_row(db, backend, add_user(db))
    authenticate_as(app, member)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )

    assert res.status_code == 403
    assert res.json()["detail"] == "You don't have access to the requested backend"


def test_registered_project_with_a_vanished_directory_is_409(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    add_local_backend(app, db)
    repo = tmp_path / "study"
    project = registered_project(db, admin_user(db), repo)
    # Any reason the directory is gone yields the same 409.
    shutil.rmtree(repo)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 409
    assert "unavailable" in res.json()["detail"]


def test_run_and_jobs_bodies_carry_the_cause_fields(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="solve_network",
            status=RunJobStatus.FAILED,
            scheduler_job_id="5346061",
            cause_class=RunJobCauseClass.RESOURCE_KILL,
            cause="slurmstepd: oom_kill",
        )
    )
    db.commit()
    client = TestClient(app)

    failed = client.get(f"/runs/{run.id}").json()["failed_job"]
    (job,) = client.get(f"/runs/{run.id}/jobs").json()["jobs"]

    for body in (failed, job):
        assert body["scheduler_job_id"] == "5346061"
        assert body["cause_class"] == "resource-kill"
        assert body["cause"] == "slurmstepd: oom_kill"
