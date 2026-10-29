"""A study on the fixture workflow, which has no workflow profile.

With no profile the study tools run their generic shape (core specs keys, no
targets, no verify network) and must still pass.
"""

import json
import time
from typing import Any

import httpx

from tests.integration.conftest import (
    OPEN_MESSAGE_STATUSES,
    POLL_INTERVAL,
    RUN_TIMEOUT,
    TOOL_TIMEOUT,
    create_session,
    ensure_workflow,
    run_turn,
    tool_result,
)

# fakellm has no YAML parser, so each payload is JSON.
SPECS = {
    "question": (
        "Does the fixture workflow produce its output?",
        "the user's framing, kept verbatim",
    ),
    "model": ("workflow", "the project's workflow has no profile"),
    "scenarios": (None, "one case, no comparison"),
    "policy": (None, "no policy in scope"),
    "extraction": ("the output file", "the artifact that answers the question"),
    "notes": (["the run must complete"], "the user wants a green run"),
}

BUNDLE = json.dumps(
    {
        "model": "workflow",
        "version_anchor": {"ref": "abc123", "date": "2026-01-01"},
        "changes": [
            {
                "key": "fail",
                "value": False,
                "justified_by": {"book": "specs", "card": "notes", "rung": "L0"},
            }
        ],
    }
)


def _message_text(message: dict[str, Any]) -> str:
    return "".join(
        part["text"] for part in message["parts"]["parts"] if part["type"] == "text"
    )


def test_an_unprofiled_workflow_runs_a_study_to_a_passing_verdict(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    ensure_workflow(api, project)
    session_id = create_session(api, project["id"])["id"]

    turn = run_turn(api, session_id, "!skill study", timeout=TOOL_TIMEOUT)
    assert turn.status == "complete", turn
    assert tool_result(turn)["loaded"] == "study", turn

    for key, (value, why) in SPECS.items():
        entry = json.dumps({"value": value, "why": why})
        turn = run_turn(
            api, session_id, f"!settle {key}\n{entry}", timeout=TOOL_TIMEOUT
        )
        assert turn.status == "complete", turn
        assert "[FAIL]" not in turn.text, turn.text

    turn = run_turn(api, session_id, "!check", timeout=TOOL_TIMEOUT)
    assert turn.status == "complete", turn
    checked = tool_result(turn)
    assert checked["stage"] == "pre-bundle", checked
    assert checked["passed"], checked

    turn = run_turn(api, session_id, f"!bundle\n{BUNDLE}", timeout=TOOL_TIMEOUT)
    assert turn.status == "complete", turn
    assert "[FAIL]" not in turn.text, turn.text

    turn = run_turn(api, session_id, "!submit", timeout=TOOL_TIMEOUT)
    assert turn.status == "complete", turn
    assert tool_result(turn)["name"], turn

    deadline = time.monotonic() + RUN_TIMEOUT
    verdict: str | None = None
    resumed_message: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        listed = api.get(f"/api/v1/agent/sessions/{session_id}/messages")
        assert listed.status_code == 200, listed.text
        messages = listed.json()
        for index, message in enumerate(messages):
            text = _message_text(message)
            if "Bundle verdict:" not in text:
                continue
            verdict = text
            resumed_message = next(
                (m for m in messages[index + 1 :] if m["role"] == "assistant"), None
            )
            break
        if (
            verdict is not None
            and resumed_message is not None
            and resumed_message["status"] not in OPEN_MESSAGE_STATUSES
        ):
            break
        time.sleep(POLL_INTERVAL)

    assert verdict is not None, f"no bundle verdict in session {session_id}"
    assert resumed_message is not None, (
        f"no assistant message followed the verdict in session {session_id}"
    )
    assert resumed_message["status"] not in OPEN_MESSAGE_STATUSES, resumed_message
    assert "Bundle verdict: pass" in verdict, verdict
