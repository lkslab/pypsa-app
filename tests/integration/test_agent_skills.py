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
    assert "[FAIL]" not in turn.text, turn.text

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
    assert "[FAIL]" not in turn.text, turn.text
