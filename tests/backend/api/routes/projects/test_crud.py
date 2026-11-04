"""Project routes: create, read, update, delete and naming."""

import json
import uuid
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    Report,
    Run,
)
from pypsa_app.backend.services.projects.project import apply_generated_project_name
from pypsa_app.backend.workdir.paths import (
    ensure_app_dir,
    project_dir,
)
from tests.backend.api.routes.projects.helpers import add_report, add_run, add_session
from tests.helpers.networks import add_network
from tests.helpers.users import (
    add_project,
    admin_user,
)


def test_create_read_update_delete_a_project(app: FastAPI, db: Session) -> None:
    client = TestClient(app)

    created = client.post("/projects/", json={"name": "grid", "description": "d"})
    assert created.status_code == 201
    body = created.json()
    assert body["name"] == "grid"
    assert body["description"] == "d"
    assert body["instance_visible"] is False
    assert body["effective_role"] == "owner"
    assert body["via_admin"] is False
    assert body["name_is_default"] is False
    project_id = body["id"]

    fetched = client.get(f"/projects/{project_id}")
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "grid"

    patched = client.patch(
        f"/projects/{project_id}", json={"name": "grid2", "instance_visible": True}
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "grid2"
    assert patched.json()["instance_visible"] is True

    deleted = client.delete(f"/projects/{project_id}")
    assert deleted.status_code == 200
    assert client.get(f"/projects/{project_id}").status_code == 404


def test_create_leaves_an_app_dir_with_no_workflow_clone(
    app: FastAPI, db: Session
) -> None:
    """A provisioned project's `.pypsa-app/` container exists the moment the row
    does, with no clone needed, so the assistant's artifacts work before any
    workflow is cloned.
    """
    client = TestClient(app)

    created = client.post("/projects/", json={"name": "grid"})
    assert created.status_code == 201
    project_id = created.json()["id"]

    workdir = project_dir(db.get(Project, uuid.UUID(project_id)))
    app_dir = workdir / ".pypsa-app"
    assert app_dir.is_dir()
    identity = app_dir / "project.json"
    assert identity.is_file()
    assert json.loads(identity.read_text())["project_id"] == project_id

    assert not (workdir / ".git").exists()
    status = client.get(f"/projects/{project_id}/workflow")
    assert status.status_code == 200
    assert status.json()["status"] == "absent"


def test_create_rejects_an_empty_name(app: FastAPI) -> None:
    client = TestClient(app)
    assert client.post("/projects/", json={"name": ""}).status_code == 422


def test_patch_rejects_an_empty_name(app: FastAPI, db: Session) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    assert client.patch(f"/projects/{project.id}", json={"name": ""}).status_code == 422


def test_create_with_no_name_assigns_the_first_untitled_project(
    app: FastAPI, db: Session
) -> None:
    admin_user(db)
    client = TestClient(app)

    created = client.post("/projects/", json={})

    assert created.status_code == 201
    body = created.json()
    assert body["name"] == "Untitled project 1"
    assert body["name_is_default"] is True


def test_a_second_create_with_no_name_assigns_the_next_untitled_project(
    app: FastAPI, db: Session
) -> None:
    admin_user(db)
    client = TestClient(app)

    client.post("/projects/", json={})
    second = client.post("/projects/", json={})

    assert second.status_code == 201
    assert second.json()["name"] == "Untitled project 2"


def test_create_with_no_name_reuses_a_freed_untitled_number(
    app: FastAPI, db: Session
) -> None:
    """The lowest free N, not max+1, so deleting "Untitled project 1" makes a
    later create take that number again rather than skip to 3."""
    admin_user(db)
    client = TestClient(app)

    first = client.post("/projects/", json={}).json()
    client.post("/projects/", json={})
    client.delete(f"/projects/{first['id']}")

    third = client.post("/projects/", json={})

    assert third.status_code == 201
    assert third.json()["name"] == "Untitled project 1"


def test_patch_with_a_name_clears_the_default_flag(app: FastAPI, db: Session) -> None:
    client = TestClient(app)
    admin_user(db)
    created = client.post("/projects/", json={}).json()
    assert created["name_is_default"] is True

    patched = client.patch(f"/projects/{created['id']}", json={"name": "renamed"})

    assert patched.status_code == 200
    assert patched.json()["name_is_default"] is False


def test_apply_generated_project_name_refuses_once_the_flag_is_clear(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db), name="already named")

    result = apply_generated_project_name(db, project.id, "A generated name")

    assert result is None
    db.refresh(project)
    assert project.name == "already named"


def test_apply_generated_project_name_writes_and_clears_the_flag(
    app: FastAPI, db: Session
) -> None:
    admin_user(db)
    client = TestClient(app)
    created = client.post("/projects/", json={}).json()
    project = db.get(Project, uuid.UUID(created["id"]))

    result = apply_generated_project_name(db, project.id, "  A   generated   name  ")

    assert result == "A generated name"
    db.refresh(project)
    assert project.name == "A generated name"
    assert project.name_is_default is False


def test_apply_generated_project_name_leaves_updated_at_unmoved(
    app: FastAPI, db: Session
) -> None:
    client = TestClient(app)
    admin_user(db)
    created = client.post("/projects/", json={}).json()
    project = db.get(Project, uuid.UUID(created["id"]))
    prior_updated_at = project.updated_at

    result = apply_generated_project_name(db, project.id, "A generated name")

    assert result == "A generated name"
    db.refresh(project)
    assert project.updated_at == prior_updated_at


def test_apply_generated_project_name_loses_to_a_rename_in_flight(
    app: FastAPI, db: Session
) -> None:
    """The flag is re-read at write time, so a rename that lands while a
    naming call is still in flight wins over the generated name."""
    client = TestClient(app)
    admin_user(db)
    created = client.post("/projects/", json={}).json()
    project = db.get(Project, uuid.UUID(created["id"]))
    client.patch(f"/projects/{created['id']}", json={"name": "renamed by user"})
    # The patch above committed through the route's own session; expire this
    # session's cached copy so the guard's `db.get` re-reads the fresh row.
    db.expire_all()

    result = apply_generated_project_name(db, project.id, "A generated name")

    assert result is None
    db.refresh(project)
    assert project.name == "renamed by user"


def test_patch_clears_the_description_with_an_explicit_null(
    app: FastAPI, db: Session
) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    project.description = "notes"
    db.commit()

    patched = client.patch(f"/projects/{project.id}", json={"description": None})

    assert patched.status_code == 200
    assert patched.json()["description"] is None


def test_patch_leaves_an_absent_description_alone(app: FastAPI, db: Session) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    project.description = "notes"
    db.commit()

    patched = client.patch(f"/projects/{project.id}", json={"name": "renamed"})

    assert patched.status_code == 200
    assert patched.json()["description"] == "notes"


def test_delete_takes_the_whole_project_with_it(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    network = add_network(project)
    run = add_run(db, project)
    report = add_report(db, project)
    session = add_session(db, owner, project)
    network_record = project_dir(project) / network
    project_workdir = project_dir(project)
    project_workdir.mkdir(parents=True, exist_ok=True)
    run_id, report_id = run.id, report.id
    session_id, project_id = session.id, project.id

    res = TestClient(app).delete(f"/projects/{project_id}")

    assert res.status_code == 200
    with new_session() as fresh:
        assert fresh.get(Run, run_id) is None
        assert fresh.get(Report, report_id) is None
        assert fresh.get(AgentSession, session_id) is None
        assert fresh.get(Project, project_id) is None
    assert not network_record.exists()
    assert not project_workdir.exists()


def test_a_registered_project_reports_a_vanished_directory(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    project = add_project(db, admin_user(db))
    project.path = str(root)
    db.commit()
    client = TestClient(app)
    assert client.get(f"/projects/{project.id}").json()["path_missing"] is False

    root.rmdir()

    assert client.get(f"/projects/{project.id}").json()["path_missing"] is True


def test_delete_of_a_registered_project_still_removes_its_app_dir(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """Delete removes a registered directory's `.pypsa-app/` but not the directory."""
    owner = admin_user(db)
    project = add_project(db, owner)
    project.path = str(tmp_path)
    db.commit()
    add_report(db, project)
    assert ensure_app_dir(project).is_dir()

    res = TestClient(app).delete(f"/projects/{project.id}")

    assert res.status_code == 200
    assert not (tmp_path / ".pypsa-app").exists()
    assert tmp_path.exists()


def test_delete_leaves_everything_outside_the_project_alone(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    other = add_project(db, owner, name="other")
    elsewhere = add_network(other, name="elsewhere")
    loose_run = add_run(db, other)
    loose_report = add_report(db, other)
    loose_session = add_session(db, owner, other)

    res = TestClient(app).delete(f"/projects/{project.id}")

    assert res.status_code == 200
    assert (project_dir(other) / elsewhere).is_dir()
    with new_session() as fresh:
        assert fresh.get(Run, loose_run.id) is not None
        assert fresh.get(Report, loose_report.id) is not None
        assert fresh.get(AgentSession, loose_session.id) is not None
        assert fresh.get(Project, other.id) is not None
