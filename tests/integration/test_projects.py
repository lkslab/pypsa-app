"""The project lifecycle over the public API: create, list, read, delete."""

from typing import Any
from uuid import uuid4

import httpx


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
