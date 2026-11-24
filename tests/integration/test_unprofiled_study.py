"""A study on the fixture workflow, which has no workflow profile.

With no profile the study tools run their generic shape (core specs keys, no
targets, no verify network) and must still pass.
"""

import json
from typing import Any

import httpx

from tests.integration.helpers import (
    OPEN_MESSAGE_STATUSES,
    POLL_INTERVAL,
    RUN_TIMEOUT,
    TOOL_TIMEOUT,
    create_session,
    ensure_workflow,
    run_turn,
    session_messages,
    tool_result,
)
from tests.support.waiting import wait_for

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

    turn = run_turn(api, session_id, "!review", timeout=TOOL_TIMEOUT)
    assert turn.status == "complete", turn
    assert tool_result(turn)["outcome"] == "reviewed", turn

    turn = run_turn(api, session_id, "!submit", timeout=TOOL_TIMEOUT)
    assert turn.status == "complete", turn
    assert tool_result(turn)["name"], turn

    last: list[str] = []

    def verdict_text() -> str | None:
        messages = session_messages(api, session_id)
        last[:] = [f"{m['role']}:{m['status']}" for m in messages]
        for index, message in enumerate(messages):
            text = _message_text(message)
            if "Bundle verdict:" not in text:
                continue
            reply = next(
                (m for m in messages[index + 1 :] if m["role"] == "assistant"), None
            )
            if reply is not None and reply["status"] not in OPEN_MESSAGE_STATUSES:
                return text
            return None
        return None

    verdict = wait_for(
        verdict_text,
        timeout=RUN_TIMEOUT,
        interval=POLL_INTERVAL,
        message=lambda: (
            f"no settled assistant message followed the bundle verdict in session "
            f"{session_id}, last statuses {last}"
        ),
    )
    assert "Bundle verdict: pass" in verdict, verdict
