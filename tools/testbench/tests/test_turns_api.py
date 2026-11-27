"""Tests for turns, span tree and span detail: over ASGITransport with FakeApp."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import httpx

from testbench.otlp import decode_traces
from tests.fake_app import FakeTurn
from tests.helpers.otlp import turn_payload

if TYPE_CHECKING:
    from fastapi import FastAPI

    from tests.fake_app import FakeApp

_PROTOBUF = "application/x-protobuf"


async def _post(http_client: httpx.AsyncClient, payload: bytes) -> None:
    response = await http_client.post(
        "/v1/traces", content=payload, headers={"content-type": _PROTOBUF}
    )
    assert response.status_code == httpx.codes.OK


def _chat_tokens(payload: bytes) -> tuple[int, int]:
    """The input/output token sum over every `chat` span in `payload`."""
    input_tokens = 0
    output_tokens = 0
    for record in decode_traces(payload):
        if record.attributes.get("gen_ai.operation.name") != "chat":
            continue
        input_tokens += int(record.attributes.get("gen_ai.usage.input_tokens") or 0)
        output_tokens += int(record.attributes.get("gen_ai.usage.output_tokens") or 0)
    return input_tokens, output_tokens


async def test_two_turns_in_message_order_with_wall_and_tool_stats(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    client = app.state.client
    session_id = UUID((await client.create_session(uuid4(), "s"))["id"])

    fake.script(session_id, [FakeTurn(text="reply one", tool_calls=["add"])])
    result_one = await client.send(session_id, "hello one")
    fake.script(session_id, [FakeTurn(text="reply two", tool_calls=["add"])])
    result_two = await client.send(session_id, "hello two")

    payload_one = await turn_payload(str(session_id), str(result_one.message_id))
    payload_two = await turn_payload(str(session_id), str(result_two.message_id))
    await _post(http_client, payload_one)
    await _post(http_client, payload_two)

    response = await http_client.get(f"/api/sessions/{session_id}/turns")

    assert response.status_code == httpx.codes.OK
    turns = response.json()
    assert [turn["message_id"] for turn in turns] == [
        str(result_one.message_id),
        str(result_two.message_id),
    ]
    expected_texts = [("hello one", "reply one"), ("hello two", "reply two")]
    expected_payloads = [payload_one, payload_two]
    for turn, (user_text, assistant_text), payload in zip(
        turns, expected_texts, expected_payloads, strict=True
    ):
        assert turn["kind"] == "user"
        assert turn["user_text"] == user_text
        assert turn["assistant_text"] == assistant_text
        assert turn["wall_ms"] > 0
        assert turn["tool_calls"] == 1
        assert turn["tool_names"] == ["add"]
        expected_input, expected_output = _chat_tokens(payload)
        assert turn["usage"]["input_tokens"] == expected_input
        assert turn["usage"]["output_tokens"] == expected_output


async def test_submit_bundle_tool_sets_bundle_submitted(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    client = app.state.client
    session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
    fake.script(session_id, [FakeTurn(text="bundling", tool_calls=["submit_bundle"])])
    result = await client.send(session_id, "please bundle")

    await _post(
        http_client,
        await turn_payload(
            str(session_id), str(result.message_id), tool_name="submit_bundle"
        ),
    )

    response = await http_client.get(f"/api/sessions/{session_id}/turns")

    turns = response.json()
    assert len(turns) == 1
    assert turns[0]["bundle_submitted"] is True
    assert turns[0]["tool_names"] == ["submit_bundle"]


async def test_resume_yields_kind_resume_with_event_text_as_user_text(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    client = app.state.client
    session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
    fake.release_resume(
        session_id, FakeTurn(text="resumed reply", event="run finished")
    )

    rows = await client.messages(session_id)
    resumed_row = next(row for row in rows if row["role"] == "assistant")
    message_id = resumed_row["id"]
    await _post(http_client, await turn_payload(str(session_id), message_id))

    response = await http_client.get(f"/api/sessions/{session_id}/turns")

    turns = response.json()
    assert len(turns) == 1
    assert turns[0]["kind"] == "resume"
    assert turns[0]["user_text"] == "run finished"
    assert turns[0]["assistant_text"] == "resumed reply"


async def test_unlisted_message_id_appears_with_kind_unknown(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    client = app.state.client
    session_id = UUID((await client.create_session(uuid4(), "s"))["id"])

    await _post(http_client, await turn_payload(str(session_id), "orphan-message-id"))

    response = await http_client.get(f"/api/sessions/{session_id}/turns")

    turns = response.json()
    assert len(turns) == 1
    assert turns[0]["kind"] == "unknown"
    assert turns[0]["message_id"] == "orphan-message-id"
    assert turns[0]["user_text"] is None
    assert turns[0]["assistant_text"] is None


async def test_span_tree_nests_by_parent_and_unknown_pair_404s(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    await _post(http_client, await turn_payload("s1", "m1"))

    response = await http_client.get("/api/sessions/s1/turns/m1/spans")

    assert response.status_code == httpx.codes.OK
    tree = response.json()
    assert len(tree) == 1
    root = tree[0]
    assert root["name"] == "turn"
    assert len(root["children"]) == 1
    invoke = root["children"][0]
    assert invoke["name"] == "invoke_agent agent"
    child_names = {child["name"] for child in invoke["children"]}
    assert child_names == {"chat function:fn:", "execute_tool add"}

    def _assert_nonnegative_durations(nodes: list[dict[str, Any]]) -> None:
        for node in nodes:
            assert node["duration_ms"] >= 0
            _assert_nonnegative_durations(node["children"])

    _assert_nonnegative_durations(tree)

    not_found = await http_client.get("/api/sessions/nope/turns/nope/spans")
    assert not_found.status_code == httpx.codes.NOT_FOUND


async def test_span_detail_of_chat_span_decodes_json_attributes(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    payload = await turn_payload("s1", "m1")
    await _post(http_client, payload)
    records = decode_traces(payload)
    chat_span = next(
        record
        for record in records
        if record.attributes.get("gen_ai.operation.name") == "chat"
    )

    response = await http_client.get(f"/api/spans/{chat_span.span_id}")

    assert response.status_code == httpx.codes.OK
    detail = response.json()
    system_instructions = detail["attributes"]["gen_ai.system_instructions"]
    assert isinstance(system_instructions, list)
    assert all(isinstance(item, dict) for item in system_instructions)
    tool_definitions = detail["attributes"]["gen_ai.tool.definitions"]
    assert tool_definitions[0]["name"] == "add"
    assert detail["input_tokens"] is not None

    missing = await http_client.get("/api/spans/does-not-exist")
    assert missing.status_code == httpx.codes.NOT_FOUND


async def test_unreachable_app_degrades_turns_to_kind_unknown(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, fake = testbench_app
    session_id = str(uuid4())
    await _post(http_client, await turn_payload(session_id, "m1"))
    fake.unreachable = True

    response = await http_client.get(f"/api/sessions/{session_id}/turns")

    assert response.status_code == httpx.codes.OK
    turns = response.json()
    assert len(turns) == 1
    assert turns[0]["kind"] == "unknown"
