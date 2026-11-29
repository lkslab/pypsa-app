"""Tests for the OTLP/HTTP receiver: decode -> store, over ASGITransport."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest
from pydantic import SecretStr

from testbench.otlp import OtlpDecodeError, decode_traces
from testbench.store import SpanStore
from tests.helpers.otlp import turn_payload, turn_payload_split

if TYPE_CHECKING:
    from fastapi import FastAPI

    from tests.fake_app import FakeApp

_PROTOBUF = "application/x-protobuf"


async def _post(
    http_client: httpx.AsyncClient, payload: bytes, *, content_type: str = _PROTOBUF
) -> httpx.Response:
    return await http_client.post(
        "/v1/traces", content=payload, headers={"content-type": content_type}
    )


async def test_post_turn_payload_returns_protobuf_200(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    payload = await turn_payload("s1", "m1")

    response = await _post(http_client, payload)

    assert response.status_code == httpx.codes.OK
    assert response.headers["content-type"].startswith(_PROTOBUF)


async def test_post_turn_payload_stores_attributed_rows(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    payload = await turn_payload("s1", "m1")

    await _post(http_client, payload)

    store: SpanStore = app.state.store
    rows = store.spans_for_message("s1", "m1")
    names = {row.name for row in rows}
    assert {"turn", "invoke_agent agent", "execute_tool add"} <= names
    assert any(name.startswith("chat function:fn:") for name in names)
    assert len(rows) == len(decode_traces(payload))
    for row in rows:
        assert row.session_id == "s1"
        assert row.message_id == "m1"


async def test_split_payload_rows_unattributed_until_turn_arrives(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    children_payload, turn_payload_bytes = await turn_payload_split("s1", "m1")
    children = decode_traces(children_payload)

    await _post(http_client, children_payload)

    store: SpanStore = app.state.store
    for record in children:
        stored = store.span(record.span_id)
        assert stored is not None
        assert stored.session_id is None
        assert stored.message_id is None

    await _post(http_client, turn_payload_bytes)

    for record in children:
        stored = store.span(record.span_id)
        assert stored is not None
        assert stored.session_id == "s1"
        assert stored.message_id == "m1"


async def test_ingest_returns_every_row_attributed_by_the_call() -> None:
    store = SpanStore(Path(":memory:"))
    children_payload, turn_payload_bytes = await turn_payload_split("s1", "m1")
    children = decode_traces(children_payload)
    turn = decode_traces(turn_payload_bytes)

    first = store.ingest(children)
    assert first == []

    second = store.ingest(turn)

    expected_ids = {record.span_id for record in [*children, *turn]}
    assert {record.span_id for record in second} == expected_ids
    for record in second:
        assert record.session_id == "s1"
        assert record.message_id == "m1"
    store.close()


async def test_duplicate_post_leaves_row_count_unchanged(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    payload = await turn_payload("s2", "m2")

    await _post(http_client, payload)
    store: SpanStore = app.state.store
    first_count = len(store.spans_for_message("s2", "m2"))

    await _post(http_client, payload)
    second_count = len(store.spans_for_message("s2", "m2"))

    assert first_count == second_count


async def test_wrong_content_type_415(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    payload = await turn_payload("s3", "m3")

    response = await _post(http_client, payload, content_type="application/json")

    unsupported_media_type = 415
    assert response.status_code == unsupported_media_type


async def test_garbage_bytes_400(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app

    response = await _post(http_client, b"this is not a valid otlp protobuf payload")

    bad_request = 400
    assert response.status_code == bad_request


async def test_decode_traces_probe_payload_shapes() -> None:
    payload = await turn_payload("s4", "m4")

    records = decode_traces(payload)

    root = next(record for record in records if record.name == "turn")
    assert len(root.span_id) == 16
    assert len(root.trace_id) == 32
    assert all(char in "0123456789abcdef" for char in root.span_id)
    assert all(char in "0123456789abcdef" for char in root.trace_id)
    assert root.parent_span_id is None
    assert root.attributes["pypsa_app.session_id"] == "s4"
    assert root.attributes["pypsa_app.message_id"] == "m4"

    invoke = next(record for record in records if record.name == "invoke_agent agent")
    assert invoke.parent_span_id == root.span_id
    assert isinstance(invoke.attributes["gen_ai.aggregated_usage.input_tokens"], int)
    assert isinstance(invoke.attributes["pydantic_ai.all_messages"], str)

    chat = next(record for record in records if record.name.startswith("chat "))
    assert isinstance(chat.attributes["gen_ai.usage.input_tokens"], int)
    assert isinstance(chat.attributes["model_request_parameters"], str)


def test_decode_traces_raises_on_malformed_payload() -> None:
    with pytest.raises(OtlpDecodeError):
        decode_traces(b"definitely not a protobuf-encoded trace export request")


async def test_spans_for_message_ordered_by_start_ns() -> None:
    store = SpanStore(Path(":memory:"))
    payload = await turn_payload("s5", "m5")
    store.ingest(decode_traces(payload))

    rows = store.spans_for_message("s5", "m5")

    assert [row.start_ns for row in rows] == sorted(row.start_ns for row in rows)
    store.close()


async def test_turn_spans_lists_turns_across_sessions_ordered_by_start() -> None:
    store = SpanStore(Path(":memory:"))
    store.ingest(decode_traces(await turn_payload("s6", "m6")))
    store.ingest(decode_traces(await turn_payload("s7", "m7")))

    turns = store.turn_spans()

    assert [row.name for row in turns] == ["turn", "turn"]
    assert {row.session_id for row in turns} == {"s6", "s7"}
    assert [row.start_ns for row in turns] == sorted(row.start_ns for row in turns)

    scoped = store.turn_spans(session_id="s6")
    assert len(scoped) == 1
    assert scoped[0].session_id == "s6"
    store.close()


# receiver token


async def test_token_set_without_header_returns_401_and_stores_nothing(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    app.state.config.receiver_token = SecretStr("s3cret")

    response = await _post(http_client, await turn_payload("s1", "m1"))

    assert response.status_code == httpx.codes.UNAUTHORIZED
    assert app.state.store.spans_for_message("s1", "m1") == []


async def test_token_set_rejects_before_reading_the_body(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    _app.state.config.receiver_token = SecretStr("s3cret")

    response = await _post(http_client, b"not protobuf", content_type="text/plain")

    assert response.status_code == httpx.codes.UNAUTHORIZED


@pytest.mark.parametrize(
    "header", ["Bearer wrong", "s3cret", "Basic s3cret", "Bearer "]
)
async def test_token_set_with_wrong_header_returns_401(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp], header: str
) -> None:
    _app, http_client, _fake = testbench_app
    _app.state.config.receiver_token = SecretStr("s3cret")

    response = await http_client.post(
        "/v1/traces",
        content=await turn_payload("s1", "m1"),
        headers={"content-type": _PROTOBUF, "authorization": header},
    )

    assert response.status_code == httpx.codes.UNAUTHORIZED


async def test_token_set_with_right_header_stores_rows(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    app.state.config.receiver_token = SecretStr("s3cret")

    response = await http_client.post(
        "/v1/traces",
        content=await turn_payload("s1", "m1"),
        headers={"content-type": _PROTOBUF, "authorization": "Bearer s3cret"},
    )

    assert response.status_code == httpx.codes.OK
    assert app.state.store.spans_for_message("s1", "m1")
