"""The project lifecycle over the public API: create, list, read, delete."""

from typing import Any
from uuid import uuid4

import httpx

from tests.integration.conftest import FIXTURE_WORKFLOW_URL, ensure_workflow


def test_new_user_has_a_personal_project(member: httpx.Client) -> None:
    """Every user gets a project named `Personal`, owned outright, on first contact.

    `ensure_personal_project` runs off the registration path, so the `member`
    fixture's user already has one without ever creating a project.
    """
    listing = member.get("/api/v1/projects/")
    assert listing.status_code == 200, listing.text
    personal = [p for p in listing.json()["data"] if p["is_personal"]]
    assert len(personal) == 1, listing.json()["data"]
    assert personal[0]["name"] == "Personal"
    assert personal[0]["effective_role"] == "owner"
    assert personal[0]["via_admin"] is False


def test_project_lifecycle(api: httpx.Client, project: dict[str, Any]) -> None:
    """A created project is listed, readable by id, and gone once deleted.

    The `project` fixture does the create, so this walks the rest of the arc and
    ends by deleting it. Its teardown tolerates the already-deleted project.
    """
    project_id = project["id"]

    # Listing defaults to newest first, so a project created moments ago is on
    # the first page even on a warm stack full of earlier ones.
    listing = api.get("/api/v1/projects/")
    assert listing.status_code == 200, listing.text
    assert project_id in [item["id"] for item in listing.json()["data"]]

    fetched = api.get(f"/api/v1/projects/{project_id}")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["name"] == project["name"]
    # No workflow has been cloned into this project yet.
    assert fetched.json()["workflow_url"] is None

    deleted = api.delete(f"/api/v1/projects/{project_id}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["message"] == "Project deleted"

    assert api.get(f"/api/v1/projects/{project_id}").status_code == 404


def test_reading_an_unknown_project_is_404(api: httpx.Client) -> None:
    """A well-formed id that matches nothing reads the same as a refused one."""
    response = api.get(f"/api/v1/projects/{uuid4()}")
    assert response.status_code == 404, response.text


def test_a_non_member_is_refused_until_the_project_turns_instance_visible(
    api: httpx.Client, member: httpx.Client, project: dict[str, Any]
) -> None:
    """No membership row and no `instance_visible` reads the same as no project.

    With no membership-management endpoint yet, the owner turning on
    `instance_visible` is the only way to grant `member` a viewer role here.
    """
    project_id = project["id"]

    hidden = member.get(f"/api/v1/projects/{project_id}")
    assert hidden.status_code == 404, hidden.text
    hidden_listing = member.get("/api/v1/projects/")
    assert hidden_listing.status_code == 200, hidden_listing.text
    assert project_id not in [p["id"] for p in hidden_listing.json()["data"]]

    made_visible = api.patch(
        f"/api/v1/projects/{project_id}", json={"instance_visible": True}
    )
    assert made_visible.status_code == 200, made_visible.text
    assert made_visible.json()["instance_visible"] is True

    visible = member.get(f"/api/v1/projects/{project_id}")
    assert visible.status_code == 200, visible.text
    assert visible.json()["effective_role"] == "viewer"
    assert visible.json()["via_admin"] is False

    visible_listing = member.get("/api/v1/projects/")
    assert visible_listing.status_code == 200, visible_listing.text
    assert project_id in [p["id"] for p in visible_listing.json()["data"]]

    # Cloning a workflow needs EDITOR, a viewer role does not qualify.
    refused = member.post(
        f"/api/v1/projects/{project_id}/workflow",
        json={"workflow": "https://example.invalid/other-workflow.git"},
    )
    assert refused.status_code == 403, refused.text

    # Changing instance_visible is OWNER-only, a viewer cannot grant itself more.
    refused_update = member.patch(
        f"/api/v1/projects/{project_id}", json={"instance_visible": False}
    )
    assert refused_update.status_code == 403, refused_update.text


def test_workflow_rejects_unknown_model(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    """A workflow that names neither a catalog id nor a git URL is a 422."""
    rejected = api.post(
        f"/api/v1/projects/{project['id']}/workflow",
        json={"workflow": "not-a-model"},
    )
    assert rejected.status_code == 422, rejected.text
    assert "pypsa-eur" in rejected.json()["detail"]


def test_workflow_default_is_the_fixture(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    """An omitted `workflow` clones the stack's own default, the fixture url.

    `compose/compose.test.yaml` points `DEFAULT_WORKFLOW` at the fixture git
    server precisely so this, and every run suite that relies on the same
    default, never reaches GitHub.
    """
    created = api.post(f"/api/v1/projects/{project['id']}/workflow", json={})
    assert created.status_code == 202, created.text

    status = api.get(f"/api/v1/projects/{project['id']}/workflow")
    assert status.status_code == 200, status.text


def test_workflow_get_reports_absent_then_ready(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    """A fresh project reports `absent`, once cloned it reports `ready` with its url."""
    status = api.get(f"/api/v1/projects/{project['id']}/workflow")
    assert status.status_code == 200, status.text
    assert status.json()["status"] == "absent"

    ensure_workflow(api, project)

    status = api.get(f"/api/v1/projects/{project['id']}/workflow")
    assert status.status_code == 200, status.text
    body = status.json()
    assert body["status"] == "ready"
    assert body["workflow_url"] == FIXTURE_WORKFLOW_URL


def test_workflows_catalog_route_is_gone(api: httpx.Client) -> None:
    """The curated-catalog listing route was removed with the pin."""
    response = api.get("/api/v1/workflows/")
    assert response.status_code == 404, response.text
