"""The project lifecycle over the public API: create, list, read, delete."""

from typing import Any
from uuid import uuid4

import httpx


def test_new_user_has_a_personal_project(member: httpx.Client) -> None:
    """Every user gets a "Personal" project, owned outright, on first contact.

    `ensure_personal_project` runs off the registration path itself, so the
    `member` fixture's freshly-approved user already has one without ever
    creating a project explicitly.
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
    # No run has pinned a workflow onto this project yet.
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

    `member` holds no role on `project` at all (there is no membership-
    management endpoint yet), so it gets the project's owner (`api`) turning
    on `instance_visible` to open a viewer role to it -- and nothing more,
    since an editor-only action still refuses.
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

    # A viewer role is not an editor role: creating the workspace needs EDITOR.
    refused = member.post(
        f"/api/v1/projects/{project_id}/workspace",
        json={"workflow": "https://example.invalid/other-workflow.git"},
    )
    assert refused.status_code == 403, refused.text

    # And a viewer cannot grant themselves more: OWNER-only.
    refused_update = member.patch(
        f"/api/v1/projects/{project_id}", json={"instance_visible": False}
    )
    assert refused_update.status_code == 403, refused_update.text
