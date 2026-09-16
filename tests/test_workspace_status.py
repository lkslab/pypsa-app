"""A failed workspace clone reads as "failed", with its reason, instead of
looking like a project nothing was ever requested for.

The clone flow's failure path unwinds the request-time pin (so a retry is
accepted again) and records the sanitized error on the row; the status routes
report it and a new request clears it. Without this a bad clone (a private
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
from pypsa_app.backend.services.workspace import (
    fail_workspace,
    pin_workspace_workflow,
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

    fail_workspace(db, project, GIT_ERROR)
    assert workspace_status(project) == "failed"
    assert project.workspace_error == GIT_ERROR
    # The pin is gone, so a retry with any workflow is accepted again.
    assert project.workflow_url is None
    assert project.workflow_ref is None

    pin_workspace_workflow(db, project, "https://example.com/other.git", None)
    assert workspace_status(project) == "pending"
    assert project.workspace_error is None


def test_fail_workspace_leaves_a_landed_clone_alone(db: Session) -> None:
    project = add_project(db, admin_user(db))
    pin_workspace_workflow(db, project, "https://example.com/wf.git", None)
    project.workflow_sha = "a" * 40
    db.commit()

    fail_workspace(db, project, GIT_ERROR)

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
    assert body["workflow_url"] is None
