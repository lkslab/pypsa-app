"""Owner-facing session routes over the public API."""

from typing import Any

import httpx

from tests.integration.helpers import (
    OPEN_MESSAGE_STATUSES,
    POLL_INTERVAL,
    TOOL_TIMEOUT,
    create_session,
    run_turn,
    session_messages,
    tool_result,
)
from tests.support.waiting import wait_for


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
    assert api.get(f"/api/v1/agent/sessions/{session_id}").status_code == 404


def _session_monitors(api: httpx.Client, session_id: str) -> list[dict[str, Any]]:
    viewed = api.get(f"/api/v1/agent/sessions/{session_id}")
    assert viewed.status_code == 200, viewed.text
    return list(viewed.json()["monitors"])


def _message_text(message: dict[str, Any]) -> str:
    return "".join(
        part["text"] for part in message["parts"]["parts"] if part["type"] == "text"
    )


def test_a_failed_clone_wakes_the_session_with_the_git_error(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    """A clone against a broken URL arms a monitor, then wakes the session
    with the git error once the reconcile tick notices the clone failed."""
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
    assert result["status"] == "cloning", result
    monitor_id = result["monitor_id"]

    armed = _session_monitors(api, session_id)
    assert len(armed) == 1, armed
    assert armed[0]["id"] == monitor_id, armed
    assert armed[0]["kind"] == "clone", armed
    assert armed[0]["state"] == "armed", armed

    last: list[str] = []

    def resumed() -> tuple[dict[str, Any], dict[str, Any]] | None:
        messages = session_messages(api, session_id)
        last[:] = [f"{m['role']}:{m['status']}" for m in messages]
        for index, message in enumerate(messages):
            if message["role"] != "event" or "not found" not in _message_text(message):
                continue
            reply = next(
                (m for m in messages[index + 1 :] if m["role"] == "assistant"), None
            )
            if reply is not None and reply["status"] not in OPEN_MESSAGE_STATUSES:
                return message, reply
            return None
        return None

    event_message, _reply = wait_for(
        resumed,
        timeout=120.0,
        interval=POLL_INTERVAL,
        message=lambda: (
            f"no settled assistant message followed the git-error event in session "
            f"{session_id} after 120s, last statuses {last}"
        ),
    )

    workflow = api.get(f"/api/v1/projects/{project['id']}/workflow")
    assert workflow.status_code == 200, workflow.text
    workflow_body = workflow.json()
    assert workflow_body["status"] == "failed", workflow_body
    assert "not found" in workflow_body["error"], workflow_body
    assert workflow_body["error"] in _message_text(event_message)

    assert _session_monitors(api, session_id) == []
