"""Run routes: the role matrix, viewer through anonymous and pending."""

import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    ProjectRole,
    Run,
    RunStatus,
    UserStatus,
)
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.workdir.paths import project_dir
from tests.backend.api.routes.runs.helpers import add_run
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    anonymous,
    authenticate_as,
)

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
