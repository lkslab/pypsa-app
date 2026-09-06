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
