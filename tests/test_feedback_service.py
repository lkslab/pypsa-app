"""Unit tests for `build_snapshot`: string truncation and the size cap.

Everything else in the feedback service is exercised end-to-end through the
routes instead.
"""

import json
import uuid
from datetime import UTC, datetime, timedelta

from pypsa_app.backend.models import AgentMessage, AgentSession
from pypsa_app.backend.services.agent.feedback import (
    PART_STRING_MAX,
    SNAPSHOT_MAX_BYTES,
    build_snapshot,
)

BASE_TIME = datetime(2024, 1, 1, tzinfo=UTC)


def _message(
    role: str, parts: dict, *, created_at: datetime, status: str = "complete"
) -> AgentMessage:
    return AgentMessage(
        id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        role=role,
        parts=parts,
        status=status,
        created_at=created_at,
    )


def _session(
    messages: list[AgentMessage], *, model: str | None = "gpt-test"
) -> AgentSession:
    session = AgentSession(
        id=uuid.uuid4(), user_id=uuid.uuid4(), project_id=uuid.uuid4(), model=model
    )
    session.messages = messages
    return session


def test_long_string_leaf_in_a_tool_call_part_is_truncated() -> None:
    long_summary = "x" * (PART_STRING_MAX + 500)
    msg = _message(
        "assistant",
        {"parts": [{"type": "tool-call", "summary": long_summary}]},
        created_at=BASE_TIME,
    )
    session = _session([msg])

    snapshot = build_snapshot(session, msg)

    summary = snapshot["messages"][0]["parts"]["parts"][0]["summary"]
    assert summary == long_summary[:PART_STRING_MAX] + "…"


def test_short_strings_are_left_untouched() -> None:
    msg = _message("assistant", {"text": "hello"}, created_at=BASE_TIME)
    session = _session([msg])

    snapshot = build_snapshot(session, msg)

    assert snapshot["messages"][0]["parts"]["text"] == "hello"
    assert snapshot == {
        "version": 1,
        "model": "gpt-test",
        "messages": [
            {"role": "assistant", "status": "complete", "parts": {"text": "hello"}}
        ],
    }


def test_size_cap_drops_oldest_messages_first_but_keeps_the_rated_one() -> None:
    big = "y" * (PART_STRING_MAX + 500)
    truncated_big = big[:PART_STRING_MAX] + "…"
    # Enough oversized messages that the snapshot must drop some to fit.
    approx_per_message = len(truncated_big) + 100
    count = SNAPSHOT_MAX_BYTES // approx_per_message + 20

    older = [
        _message("user", {"body": big}, created_at=BASE_TIME + timedelta(seconds=i))
        for i in range(count)
    ]
    rated = _message(
        "assistant",
        {"body": "final answer"},
        created_at=BASE_TIME + timedelta(seconds=count + 1),
    )
    session = _session([*older, rated])

    snapshot = build_snapshot(session, rated)

    encoded = json.dumps(snapshot).encode()
    assert len(encoded) <= SNAPSHOT_MAX_BYTES

    kept_bodies = [m["parts"]["body"] for m in snapshot["messages"]]
    full_ordered_bodies = [truncated_big] * len(older) + ["final answer"]
    assert kept_bodies == full_ordered_bodies[-len(kept_bodies) :]
    assert kept_bodies[-1] == "final answer"
    assert len(kept_bodies) < len(full_ordered_bodies)


def test_messages_list_stops_at_the_rated_message() -> None:
    before = _message("user", {"text": "q1"}, created_at=BASE_TIME)
    rated = _message(
        "assistant", {"text": "a1"}, created_at=BASE_TIME + timedelta(seconds=1)
    )
    after = _message(
        "user",
        {"text": "q2 after rating"},
        created_at=BASE_TIME + timedelta(seconds=2),
    )
    session = _session([before, rated, after])

    snapshot = build_snapshot(session, rated)

    assert [m["parts"]["text"] for m in snapshot["messages"]] == ["q1", "a1"]


def test_snapshot_omits_superseded_messages() -> None:
    prompt = _message("user", {"text": "q"}, created_at=BASE_TIME)
    old = _message(
        "assistant", {"text": "old"}, created_at=BASE_TIME + timedelta(seconds=1)
    )
    old.active = False
    rated = _message(
        "assistant", {"text": "new"}, created_at=BASE_TIME + timedelta(seconds=2)
    )
    session = _session([prompt, old, rated])

    snapshot = build_snapshot(session, rated)

    assert [m["parts"]["text"] for m in snapshot["messages"]] == ["q", "new"]
