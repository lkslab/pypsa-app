"""Owner-facing session artifact routes over the public API.

The routes under test give an observer (later, the eval harness) a read-only
window onto a session's report.md/tracker.yaml and the referee's verdicts on
them, without ever writing into the session dir itself.
"""

from typing import Any
from uuid import uuid4

import httpx

from tests.integration.conftest import ensure_workspace


def _create_session(api: httpx.Client, project_id: str) -> dict[str, Any]:
    response = api.post(
        "/api/v1/agent/sessions/",
        json={"name": f"it-artifacts-{uuid4().hex[:8]}", "project_id": project_id},
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


def test_artifact_routes_over_a_project_session(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    """A fresh session's report.md is unwritten, and the check runs anyway."""
    ensure_workspace(api, project)
    session = _create_session(api, project["id"])
    session_id = session["id"]

    missing = api.get(f"/api/v1/agent/sessions/{session_id}/artifacts/report.md")
    assert missing.status_code == 404, missing.text

    checked = api.get(
        f"/api/v1/agent/sessions/{session_id}/artifacts/check",
        params={"stage": "scoping"},
    )
    assert checked.status_code == 200, checked.text
    body = checked.json()
    assert body["stage"] == "scoping"
    assert body["run_prefix"] is None

    deleted = api.delete(f"/api/v1/agent/sessions/{session_id}")
    assert deleted.status_code == 204, deleted.text


def test_a_session_is_private_to_its_creator_even_from_an_admin(
    api: httpx.Client, member: httpx.Client, project: dict[str, Any]
) -> None:
    """Every ordinary route 404s a session for anyone but the user who made it.

    `api` is the admin here, and the admin capability still does not reach in:
    the back channel under `/admin/sessions` is the one sanctioned door around
    that, exercised separately below. No workspace needed: session creation
    only demands EDITOR on the project, not a materialized clone.
    """
    session = _create_session(api, project["id"])
    session_id = session["id"]

    # Ownership-gated, not project-gated: even a project member or an admin
    # reaching through the admin capability would read the same 404 here.
    refused = member.patch(
        f"/api/v1/agent/sessions/{session_id}", json={"name": "hijacked"}
    )
    assert refused.status_code == 404, refused.text

    # The creator's own list is a bare array, not a paginated envelope.
    listed = api.get("/api/v1/agent/sessions/")
    assert listed.status_code == 200, listed.text
    assert session_id in [s["id"] for s in listed.json()]

    # The admin back channel across every user/project, paginated like other
    # admin listings; a high limit keeps a warm stack's history from pushing
    # this session off the default page.
    admin_listed = api.get(
        "/api/v1/admin/sessions",
        params={"limit": 500, "sort_by": "created_at", "sort_dir": "desc"},
    )
    assert admin_listed.status_code == 200, admin_listed.text
    assert session_id in [s["id"] for s in admin_listed.json()["data"]]

    admin_deleted = api.delete(f"/api/v1/admin/sessions/{session_id}")
    assert admin_deleted.status_code == 204, admin_deleted.text
    assert api.get(f"/api/v1/agent/sessions/{session_id}/messages").status_code == 404
