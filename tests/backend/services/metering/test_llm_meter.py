"""The LLM meter, an HTTP transport hook that writes one ledger row per request."""

import gzip
import json
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentMessage,
    LedgerEntry,
    MessageStatus,
    Meter,
)
from pypsa_app.backend.services.metering.llm import (
    MeteringTransport,
    UsageContext,
    current_usage_context,
    usage_context,
)
from tests.support.agent_monitors import add_session
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user
from tests.support.worlds import *  # noqa: F403

URL = "http://llm.test/v1/chat/completions"
PRICES = {
    "m": {"input": 3, "output": 15, "cache_read": 0.3, "cache_write": 3.75},
}
USAGE = {
    "prompt_tokens": 1000,
    "completion_tokens": 100,
    "total_tokens": 1100,
    "prompt_tokens_details": {"cached_tokens": 400, "cache_write_tokens": 100},
}


def _json_body(model: str = "m", usage: dict | None = USAGE) -> dict:
    body: dict = {"id": "x", "object": "chat.completion", "model": model, "choices": []}
    if usage is not None:
        body["usage"] = usage
    return body


def _sse(model: str = "m", usage: dict | None = USAGE) -> bytes:
    chunks = [
        {"model": model, "choices": [{"delta": {"content": "hi"}}], "usage": None},
        {"model": model, "choices": [], "usage": usage},
    ]
    lines = [f"data: {json.dumps(c)}\n\n" for c in chunks] + ["data: [DONE]\n\n"]
    return "".join(lines).encode()


class FakeInner(httpx.AsyncBaseTransport):
    def __init__(
        self,
        status: int = 200,
        *,
        body: dict | None = None,
        sse=None,
        gzip_sse: bool = False,
    ):
        self.gzip_sse = gzip_sse
        self.status = status
        self.body = body
        self.sse = sse
        self.requests: list[dict] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        if self.sse is not None:
            headers = {"content-type": "text/event-stream"}
            data = self.sse
            if self.gzip_sse and "gzip" in request.headers.get("accept-encoding", ""):
                headers["content-encoding"] = "gzip"
                data = gzip.compress(data)
            return httpx.Response(self.status, headers=headers, stream=_Chunks(data))
        return httpx.Response(self.status, json=self.body)


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def __aiter__(self):
        # Split mid-line, as a network would.
        mid = len(self.data) // 2
        yield self.data[:mid]
        yield self.data[mid:]


class World:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.user = add_user(db)
        self.project = add_project(db, self.user)
        session = add_session(db, self.user, self.project)
        self.message = AgentMessage(
            session_id=session.id,
            role="assistant",
            parts={},
            status=MessageStatus.STREAMING,
        )
        db.add(self.message)
        db.commit()
        self.ctx = UsageContext(self.user.id, self.project.id, self.message.id)

    def rows(self) -> list[LedgerEntry]:
        self.db.expire_all()
        return list(self.db.scalars(select(LedgerEntry)))

    def columns(self) -> tuple[int | None, ...]:
        self.db.expire_all()
        m = self.db.get(AgentMessage, self.message.id)
        return (
            m.input_tokens,
            m.output_tokens,
            m.cache_read_tokens,
            m.cache_write_tokens,
        )


@pytest.fixture
def world(engine_db: Session) -> World:
    settings_override(billing_llm_prices=PRICES)
    return World(engine_db)


async def _post(inner: FakeInner, *, stream: bool = False, model: str = "m"):
    async with httpx.AsyncClient(transport=MeteringTransport(inner)) as client:
        body = {"model": model, "messages": [], "stream": stream}
        response = await client.post(URL, json=body)
        await response.aread()
    return response


async def test_a_non_stream_request_writes_one_priced_row(world: World) -> None:
    with usage_context(world.ctx):
        response = await _post(FakeInner(body=_json_body()))

    assert response.json()["model"] == "m"
    (row,) = world.rows()
    assert (row.meter, row.unit, row.resource) == (Meter.LLM, "token", "m")
    assert row.source_kind == "message"
    assert row.source_id == str(world.message.id)
    assert row.user_id == world.user.id
    assert row.project_id == world.project.id
    assert row.quantity == Decimal(1100)
    # 500 uncached in, 100 out, 400 cache read, 100 cache write, per million tokens.
    assert row.amount == -(500 * 3 + 100 * 15 + 400 * 0.3 + 100 * 3.75)
    assert row.detail["input_tokens"] == 1000
    assert row.detail["cache_read_tokens"] == 400
    assert row.detail["cache_write_tokens"] == 100
    assert row.detail["output_tokens"] == 100
    assert Decimal(row.detail["unit_prices"]["cache_write"]) == Decimal("3.75")
    assert world.columns() == (1000, 100, 400, 100)


async def test_a_stream_request_writes_one_row_from_the_final_chunk(
    world: World,
) -> None:
    inner = FakeInner(sse=_sse())
    with usage_context(world.ctx):
        response = await _post(inner, stream=True)

    assert b"[DONE]" in response.content
    (row,) = world.rows()
    assert row.quantity == Decimal(1100)
    assert world.columns() == (1000, 100, 400, 100)


async def test_a_gzip_capable_stream_is_still_metered(world: World) -> None:
    inner = FakeInner(sse=_sse(), gzip_sse=True)
    with usage_context(world.ctx):
        response = await _post(inner, stream=True)

    assert b"[DONE]" in response.content
    (row,) = world.rows()
    assert row.quantity == Decimal(1100)


async def test_include_usage_is_injected_when_absent(world: World) -> None:
    inner = FakeInner(sse=_sse())
    with usage_context(world.ctx):
        await _post(inner, stream=True)

    assert inner.requests[0]["stream_options"]["include_usage"] is True


async def test_an_unknown_model_writes_a_zero_priced_row(world: World) -> None:
    with usage_context(world.ctx):
        await _post(FakeInner(body=_json_body("other")), model="other")

    (row,) = world.rows()
    assert (row.resource, row.amount, row.unit_price) == ("other", 0, 0)
    assert row.quantity == Decimal(1100)


async def test_an_http_error_writes_no_row(world: World) -> None:
    with usage_context(world.ctx):
        await _post(FakeInner(500, body={"error": "boom"}))

    assert world.rows() == []
    assert world.columns() == (None, None, None, None)


async def test_a_response_without_usage_writes_no_row(world: World) -> None:
    with usage_context(world.ctx):
        await _post(FakeInner(body=_json_body(usage=None)))

    assert world.rows() == []


async def test_no_context_writes_no_row(world: World) -> None:
    assert current_usage_context() is None
    await _post(FakeInner(body=_json_body()))

    assert world.rows() == []


async def test_other_endpoints_are_not_metered(world: World) -> None:
    inner = FakeInner(body={"data": []})
    async with httpx.AsyncClient(transport=MeteringTransport(inner)) as client:
        with usage_context(world.ctx):
            await client.post("http://llm.test/v1/embeddings", json={"usage": USAGE})

    assert world.rows() == []


async def test_the_message_columns_accumulate_over_requests(world: World) -> None:
    with usage_context(world.ctx):
        await _post(FakeInner(body=_json_body()))
        await _post(FakeInner(sse=_sse()), stream=True)

    assert len(world.rows()) == 2
    assert world.columns() == (2000, 200, 800, 200)


async def test_a_turn_that_fails_after_one_request_keeps_its_row(
    world: World,
) -> None:
    async def failing_turn() -> None:
        with usage_context(world.ctx):
            await _post(FakeInner(body=_json_body()))
            raise RuntimeError("turn failed")

    with pytest.raises(RuntimeError):
        await failing_turn()

    assert len(world.rows()) == 1
    assert world.columns() == (1000, 100, 400, 100)


async def test_the_context_is_restored_on_exit(world: World) -> None:
    with usage_context(world.ctx):
        assert current_usage_context() == world.ctx
    assert current_usage_context() is None
