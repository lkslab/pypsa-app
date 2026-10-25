"""Owner-facing session artifact routes over the public API.

The routes under test give an observer (later, the eval harness) a read-only
window onto a session's specs.yaml and the referee's verdict on it, without
ever writing into the session dir itself.
"""

import time
from typing import Any

import httpx

from tests.integration.conftest import (
    OPEN_MESSAGE_STATUSES,
    POLL_INTERVAL,
    TOOL_TIMEOUT,
    create_session,
    ensure_workflow,
    run_turn,
    tool_result,
)


def test_artifact_routes_over_a_project_session(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    """report.md is no artifact (the Project report is a report row), a fresh
    session's specs.yaml is the empty scaffold, and the check runs anyway."""
    ensure_workflow(api, project)
    session = create_session(api, project["id"])
    session_id = session["id"]

    missing = api.get(f"/api/v1/agent/sessions/{session_id}/artifacts/report.md")
    assert missing.status_code == 404, missing.text
    scaffold = api.get(f"/api/v1/agent/sessions/{session_id}/artifacts/specs.yaml")
    assert scaffold.status_code == 200, scaffold.text
    assert "schema_version" in scaffold.json()["content"]

    checked = api.get(
        f"/api/v1/agent/sessions/{session_id}/artifacts/check",
        params={"stage": "scoping"},
    )
    assert checked.status_code == 200, checked.text
    body = checked.json()
    assert body["stage"] == "scoping"
    assert body["run_prefixes"] == []
    assert "report" not in body

    deleted = api.delete(f"/api/v1/agent/sessions/{session_id}")
    assert deleted.status_code == 204, deleted.text


def test_a_session_is_private_to_its_creator_even_from_an_admin(
    api: httpx.Client, member: httpx.Client, project: dict[str, Any]
) -> None:
    """Ordinary session routes 404 for anyone but the creator, admin included.

    The admin back channel under `/admin/sessions`, exercised below, is the
    one sanctioned door around that.
    """
    session = create_session(api, project["id"])
    session_id = session["id"]

    # Ownership-gated, not project-gated, a mere project member reads a 404 too.
    refused = member.patch(
        f"/api/v1/agent/sessions/{session_id}", json={"name": "hijacked"}
    )
    assert refused.status_code == 404, refused.text

    # The creator's own list is a bare array, not a paginated envelope.
    listed = api.get("/api/v1/agent/sessions/")
    assert listed.status_code == 200, listed.text
    assert session_id in [s["id"] for s in listed.json()]

    # High limit keeps a warm stack's history from pushing this session off the page.
    admin_listed = api.get(
        "/api/v1/admin/sessions",
        params={"limit": 500, "sort_by": "created_at", "sort_dir": "desc"},
    )
    assert admin_listed.status_code == 200, admin_listed.text
    assert session_id in [s["id"] for s in admin_listed.json()["data"]]

    admin_deleted = api.delete(f"/api/v1/admin/sessions/{session_id}")
    assert admin_deleted.status_code == 204, admin_deleted.text
    assert api.get(f"/api/v1/agent/sessions/{session_id}/messages").status_code == 404


def _session_monitors(api: httpx.Client, session_id: str) -> list[dict[str, Any]]:
    listed = api.get("/api/v1/agent/sessions/")
    assert listed.status_code == 200, listed.text
    session = next(s for s in listed.json() if s["id"] == session_id)
    return list(session["monitors"])


def _message_text(message: dict[str, Any]) -> str:
    return "".join(
        part["text"] for part in message["parts"]["parts"] if part["type"] == "text"
    )


def test_a_failed_clone_wakes_the_session_with_the_git_error(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    """A clone against a broken URL arms a monitor, then wakes the session
    with the git error once the reconcile tick notices the task failed."""
    session = create_session(api, project["id"])
    session_id = session["id"]

    turn = run_turn(
        api,
        session_id,
        "!workflow http://gitserver/missing.git",
        timeout=TOOL_TIMEOUT,
    )
    assert turn.status == "complete", turn
    assert len(turn.tool_calls) == 1, turn.tool_calls
    assert turn.tool_calls[0]["name"] == "clone_workflow", turn.tool_calls

    result = tool_result(turn)
    assert result["status"] == "pending", result
    monitor_id = result["monitor_id"]

    armed = _session_monitors(api, session_id)
    assert len(armed) == 1, armed
    assert armed[0]["id"] == monitor_id, armed
    assert armed[0]["kind"] == "task", armed
    assert armed[0]["state"] == "armed", armed

    deadline = time.monotonic() + 120.0
    event_message: dict[str, Any] | None = None
    resumed_message: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        listed = api.get(f"/api/v1/agent/sessions/{session_id}/messages")
        assert listed.status_code == 200, listed.text
        messages = listed.json()
        for index, message in enumerate(messages):
            if message["role"] != "event" or "not found" not in _message_text(message):
                continue
            event_message = message
            resumed_message = next(
                (m for m in messages[index + 1 :] if m["role"] == "assistant"), None
            )
            break
        if (
            event_message is not None
            and resumed_message is not None
            and resumed_message["status"] not in OPEN_MESSAGE_STATUSES
        ):
            break
        time.sleep(POLL_INTERVAL)

    assert event_message is not None, (
        f"no event message carrying the git error landed in session {session_id} "
        "after 120s"
    )
    assert resumed_message is not None, (
        f"no assistant message followed the event message in session {session_id}"
    )
    assert resumed_message["status"] not in OPEN_MESSAGE_STATUSES, resumed_message

    workflow = api.get(f"/api/v1/projects/{project['id']}/workflow")
    assert workflow.status_code == 200, workflow.text
    workflow_body = workflow.json()
    assert workflow_body["status"] == "failed", workflow_body
    assert "not found" in workflow_body["error"], workflow_body
    assert workflow_body["error"] in _message_text(event_message)

    assert _session_monitors(api, session_id) == []
