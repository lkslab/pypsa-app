"""A study on the fixture workflow, which has no workflow profile.

The fixture is no known model, so the assistant, the referee and the bundle
layer all run their generic shape: core specs keys only, no targets, no
verify network. A verified run must still settle with a passing verdict.
"""

import time
from typing import Any

import httpx

from tests.integration.conftest import (
    POLL_INTERVAL,
    RUN_TIMEOUT,
    TOOL_TIMEOUT,
    create_session,
    ensure_workflow,
    run_turn,
    tool_result,
)

SPECS = """\
schema_version: "1"
keys:
  question:
    value: "Does the fixture workflow produce its output?"
    why: "the user's framing, kept verbatim"
  model:
    value: workflow
    why: "the project's workflow has no profile"
  scenarios:
    value: null
    why: "one case, no comparison"
  policy:
    value: null
    why: "no policy in scope"
  extraction:
    value: "the output file"
    why: "the artifact that answers the question"
  notes:
    value: ["the run must complete"]
    why: "the user wants a green run"
"""

BUNDLE = """\
schema_version: "1"
problem: "unprofiled fixture study"
model: workflow
version_anchor:
  ref: abc123
  date: "2026-01-01"
iterations:
  - id: 1
    trigger:
      kind: initial
    changes:
      - kind: config
        payload:
          key: fail
          value: false
        justified_by:
          book: specs
          card: notes
          rung: L0
    extraction: []
    run: null
"""


def test_an_unprofiled_workflow_runs_a_study_to_a_passing_verdict(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    ensure_workflow(api, project)
    session_id = create_session(api, project["id"])["id"]

    turn = run_turn(api, session_id, "!skill study", timeout=TOOL_TIMEOUT)
    assert turn.status == "complete", turn
    assert tool_result(turn)["loaded"] == "study", turn

    turn = run_turn(
        api, session_id, f"!artifact specs.yaml\n{SPECS}", timeout=TOOL_TIMEOUT
    )
    assert turn.status == "complete", turn
    assert "[FAIL]" not in turn.text, turn.text

    checked = api.get(
        f"/api/v1/agent/sessions/{session_id}/artifacts/check",
        params={"stage": "pre-bundle"},
    )
    assert checked.status_code == 200, checked.text
    body = checked.json()
    assert body["stage"] == "pre-bundle", body
    assert body["passed"], body

    turn = run_turn(
        api, session_id, f"!artifact bundle.yaml\n{BUNDLE}", timeout=TOOL_TIMEOUT
    )
    assert turn.status == "complete", turn
    assert "[FAIL]" not in turn.text, turn.text

    turn = run_turn(api, session_id, "!submit", timeout=TOOL_TIMEOUT)
    assert turn.status == "complete", turn
    assert tool_result(turn)["name"], turn

    deadline = time.monotonic() + RUN_TIMEOUT
    verdict: str | None = None
    while time.monotonic() < deadline:
        listed = api.get(f"/api/v1/agent/sessions/{session_id}/messages")
        assert listed.status_code == 200, listed.text
        for message in listed.json():
            text = "".join(
                part["text"]
                for part in message["parts"]["parts"]
                if part["type"] == "text"
            )
            if "Bundle verdict:" in text:
                verdict = text
        if verdict is not None:
            break
        time.sleep(POLL_INTERVAL)

    assert verdict is not None, f"no bundle verdict in session {session_id}"
    assert "Bundle verdict: pass" in verdict, verdict
