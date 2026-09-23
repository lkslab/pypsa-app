"""A failed workspace clone reads as "failed", with its reason, instead of
looking like a project nothing was ever requested for.

The clone flow's failure path records the sanitized error on the row (the
pin stays put, a retry must pass the same url or none); the status routes
report it and a new attempt clears it. Without this a bad clone (a private
default repo with no credentials, say) left the project indistinguishable
from a fresh one, and the assistant re-queued the same doomed clone every turn.
"""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.models import Project
from pypsa_app.backend.process.command import GitError
from pypsa_app.backend.services.projects.workspace import (
    begin_workspace_attempt,
    pin_workspace_workflow,
    record_workspace_failure,
    workspace_status,
)
from pypsa_app.backend.tasks import flows
from tests.helpers.users import add_project, admin_user


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((projects_router, "/projects"))


GIT_ERROR = (
    "fatal: could not read Username for 'https://github.com': terminal prompts disabled"
)


def test_status_walks_absent_pending_failed_and_back_to_pending(db: Session) -> None:
    project = add_project(db, admin_user(db))
    assert workspace_status(project) == "absent"

    pin_workspace_workflow(db, project, "https://example.com/wf.git", None)
    assert workspace_status(project) == "pending"

    record_workspace_failure(project.id, GIT_ERROR)
    db.expire_all()
    assert workspace_status(project) == "failed"
    assert project.workspace_error == GIT_ERROR
    # The pin stays, so a retry must name the same workflow or none.
    assert project.workflow_url == "https://example.com/wf.git"

    pin_workspace_workflow(db, project, None, None)
    begin_workspace_attempt(db, project)
    assert workspace_status(project) == "pending"
    assert project.workspace_error is None


def test_record_workspace_failure_leaves_a_landed_clone_alone(db: Session) -> None:
    project = add_project(db, admin_user(db))
    pin_workspace_workflow(db, project, "https://example.com/wf.git", None)
    project.workflow_sha = "a" * 40
    db.commit()

    record_workspace_failure(project.id, GIT_ERROR)
    db.expire_all()

    assert project.workspace_error is None
    assert project.workflow_url == "https://example.com/wf.git"


def test_the_flow_failure_records_the_reason_the_status_route_reports(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(app)
    project_id = client.post("/projects/", json={"name": "grid"}).json()["id"]
    project = db.get(Project, uuid.UUID(project_id))
    pin_workspace_workflow(db, project, None, None)
    db.expire_all()

    def failing_clone(**_kwargs: object) -> str:
        raise GitError(GIT_ERROR)

    monkeypatch.setattr(flows, "clone_workspace", failing_clone)

    result = flows.create_workspace_flow(
        project_id=project_id, workflow_url="https://example.com/wf.git", ref=None
    )

    assert result["status"] == "error"
    assert result["error"] == GIT_ERROR
    status = client.get(f"/projects/{project_id}/workspace")
    assert status.status_code == 200
    body = status.json()
    assert body["status"] == "failed"
    assert body["error"] == GIT_ERROR
