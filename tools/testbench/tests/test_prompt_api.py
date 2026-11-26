"""Tests for the prompt document and prompt diff routes: over ASGITransport."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

import httpx

from tests.helpers.otlp import turn_payload, turn_payload_split

if TYPE_CHECKING:
    from fastapi import FastAPI

    from tests.fake_app import FakeApp

_PROTOBUF = "application/x-protobuf"


async def _post(http_client: httpx.AsyncClient, payload: bytes) -> None:
    response = await http_client.post(
        "/v1/traces", content=payload, headers={"content-type": _PROTOBUF}
    )
    assert response.status_code == httpx.codes.OK


async def test_prompt_of_ingested_turn(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    await _post(http_client, await turn_payload("s1", "m1"))

    response = await http_client.get("/api/sessions/s1/turns/m1/prompt")

    assert response.status_code == httpx.codes.OK
    document = response.json()
    assert document["session_id"] == "s1"
    assert document["message_id"] == "m1"
    assert document["instructions"] == "Be terse."
    assert document["tools"] == ["add"]
    assert '"type": "integer"' in document["text"]
    assert "# System instructions" in document["text"]
    assert "Be terse." in document["text"]
    assert "## add" in document["text"]


async def test_diff_of_identical_payload_params_is_empty(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    session_id = str(uuid4())
    message_a = str(uuid4())
    message_b = str(uuid4())
    await _post(http_client, await turn_payload(session_id, message_a))
    await _post(http_client, await turn_payload(session_id, message_b))

    response = await http_client.get(
        "/api/prompt-diff",
        params={"a": f"{session_id}/{message_a}", "b": f"{session_id}/{message_b}"},
    )

    assert response.status_code == httpx.codes.OK
    body = response.json()
    assert body["diff"] == ""
    assert body["a"]["message_id"] == message_a
    assert body["b"]["message_id"] == message_b


async def test_diff_of_differing_instructions_shows_both_texts(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    session_id = str(uuid4())
    message_a = str(uuid4())
    message_b = str(uuid4())
    await _post(
        http_client, await turn_payload(session_id, message_a, instructions="Be terse.")
    )
    await _post(
        http_client,
        await turn_payload(session_id, message_b, instructions="Be verbose."),
    )

    response = await http_client.get(
        "/api/prompt-diff",
        params={"a": f"{session_id}/{message_a}", "b": f"{session_id}/{message_b}"},
    )

    assert response.status_code == httpx.codes.OK
    diff = response.json()["diff"]
    assert f"--- {session_id}/{message_a}" in diff
    assert f"+++ {session_id}/{message_b}" in diff
    assert "-Be terse." in diff
    assert "+Be verbose." in diff


async def test_diff_across_two_sessions(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    session_a = str(uuid4())
    session_b = str(uuid4())
    message_a = str(uuid4())
    message_b = str(uuid4())
    await _post(http_client, await turn_payload(session_a, message_a))
    await _post(http_client, await turn_payload(session_b, message_b))

    response = await http_client.get(
        "/api/prompt-diff",
        params={"a": f"{session_a}/{message_a}", "b": f"{session_b}/{message_b}"},
    )

    assert response.status_code == httpx.codes.OK
    body = response.json()
    assert body["diff"] == ""
    assert body["a"]["session_id"] == session_a
    assert body["b"]["session_id"] == session_b


async def test_unknown_pair_404s(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app

    response = await http_client.get("/api/sessions/nope/turns/nope/prompt")

    assert response.status_code == httpx.codes.NOT_FOUND


async def test_trace_with_only_turn_span_409s(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    _children, turn_only = await turn_payload_split("s1", "m1")
    await _post(http_client, turn_only)

    response = await http_client.get("/api/sessions/s1/turns/m1/prompt")

    assert response.status_code == httpx.codes.CONFLICT
    assert response.json()["detail"] == "turn has no model request yet"


async def test_malformed_ref_422s(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    session_id = str(uuid4())
    message_id = str(uuid4())

    no_slash = await http_client.get(
        "/api/prompt-diff",
        params={"a": "not-a-ref", "b": f"{session_id}/{message_id}"},
    )
    assert no_slash.status_code == httpx.codes.UNPROCESSABLE_ENTITY

    not_uuid_shaped = await http_client.get(
        "/api/prompt-diff",
        params={"a": "s1/m1", "b": f"{session_id}/{message_id}"},
    )
    assert not_uuid_shaped.status_code == httpx.codes.UNPROCESSABLE_ENTITY

    too_many_parts = await http_client.get(
        "/api/prompt-diff",
        params={
            "a": f"{session_id}/{message_id}/extra",
            "b": f"{session_id}/{message_id}",
        },
    )
    assert too_many_parts.status_code == httpx.codes.UNPROCESSABLE_ENTITY
