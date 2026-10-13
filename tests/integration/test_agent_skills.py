"""Invoking a skill directly forces it into the session, with no `!skill` turn."""

from typing import Any

import httpx

from tests.integration.conftest import (
    TOOL_TIMEOUT,
    create_session,
    ensure_workflow,
    run_turn,
)

SPECS = """\
schema_version: "1"
keys:
  question:
    value: "Does the fixture workflow produce its output?"
    why: "the user's framing, kept verbatim"
"""


def _assert_artifact_written(text: str) -> None:
    """`write_artifact` ran, not just a turn that completed.

    Without the skill's toolset the fake model's call hits an unknown tool, and
    the turn still completes with that retry message as its text.
    """
    assert "Unknown tool" not in text, text
    assert "[FAIL]" not in text, text
    # The tool's result (`{"name": ..., "verdict": ...}`) is echoed as the answer.
    assert "specs.yaml" in text, text
    assert "verdict" in text, text


def test_an_invoked_skill_is_loaded_for_the_first_and_every_later_turn(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    ensure_workflow(api, project)
    session_id = create_session(api, project["id"])["id"]

    turn = run_turn(
        api,
        session_id,
        f"!artifact specs.yaml\n{SPECS}",
        timeout=TOOL_TIMEOUT,
        skill="study",
    )
    assert turn.status == "complete", turn
    _assert_artifact_written(turn.text)

    session = api.get(f"/api/v1/agent/sessions/{session_id}")
    assert session.status_code == 200, session.text
    assert session.json()["skills"] == ["study"], session.json()
    assert session.json()["invoked_skills"] == ["study"], session.json()

    turn = run_turn(
        api,
        session_id,
        f"!artifact specs.yaml\n{SPECS}",
        timeout=TOOL_TIMEOUT,
    )
    assert turn.status == "complete", turn
    _assert_artifact_written(turn.text)
