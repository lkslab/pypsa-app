"""The LLM meter, an HTTP transport under the model that writes one ledger row per
chat completion request, and adds its tokens to the turn's message row."""

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import AsyncIterator, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx
from pydantic_ai.usage import RequestUsage
from sqlalchemy import func, update

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage, Meter
from pypsa_app.backend.services.metering import prices
from pypsa_app.backend.services.metering.ledger import record_usage

logger = logging.getLogger(__name__)

_PRICE_SCALE = Decimal(1).scaleb(-9)
_warned_models: set[str] = set()


@dataclass(frozen=True)
class UsageContext:
    """Who a metered call is for. The message is the turn's assistant row."""

    user_id: uuid.UUID
    project_id: uuid.UUID | None
    message_id: uuid.UUID | None


_context: ContextVar[UsageContext | None] = ContextVar("usage_context", default=None)


@contextlib.contextmanager
def usage_context(ctx: UsageContext) -> Iterator[None]:
    token = _context.set(ctx)
    try:
        yield
    finally:
        _context.reset(token)


def current_usage_context() -> UsageContext | None:
    return _context.get()


@dataclass(frozen=True)
class _Counts:
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int


def _counts(usage: dict[str, Any], model: str, request: httpx.Request) -> _Counts:
    """Token counts with pydantic-ai semantics, input includes cached tokens."""
    data = {k: v for k, v in usage.items() if v is not None}
    extracted = RequestUsage.extract(
        {"model": model, "usage": data},
        provider="openai",
        provider_url=f"{request.url.scheme}://{request.url.netloc.decode()}",
        provider_fallback="openai",
        api_flavor="chat",
    )
    details = data.get("prompt_tokens_details")
    if isinstance(details, dict) and isinstance(details.get("cache_write_tokens"), int):
        extracted.cache_write_tokens = details["cache_write_tokens"]
    return _Counts(
        extracted.input_tokens,
        extracted.output_tokens,
        extracted.cache_read_tokens,
        extracted.cache_write_tokens,
    )


def _prices_for(*models: str | None) -> dict[str, Decimal]:
    for name in models:
        if name and (price := prices.llm_price(name)) is not None:
            return prices.token_unit_prices(price)
    unpriced = next((m for m in models if m), "")
    if unpriced not in _warned_models:
        _warned_models.add(unpriced)
        logger.warning("No LLM price for model, metered at zero: %s", unpriced)
    return dict.fromkeys(("input", "output", "cache_read", "cache_write"), Decimal(0))


def _write(
    ctx: UsageContext, counts: _Counts, response_model: str | None, request_model: str
) -> None:
    unit_prices = _prices_for(response_model, request_model)
    uncached = max(
        counts.input_tokens - counts.cache_read_tokens - counts.cache_write_tokens, 0
    )
    amount = (
        uncached * unit_prices["input"]
        + counts.output_tokens * unit_prices["output"]
        + counts.cache_read_tokens * unit_prices["cache_read"]
        + counts.cache_write_tokens * unit_prices["cache_write"]
    )
    quantity = Decimal(counts.input_tokens + counts.output_tokens)
    if quantity == 0:
        return
    blended = (amount / quantity).quantize(_PRICE_SCALE)
    with new_session() as db:
        record_usage(
            db,
            user_id=ctx.user_id,
            project_id=ctx.project_id,
            meter=Meter.LLM,
            resource=response_model or request_model,
            unit="token",
            quantity=quantity,
            unit_price=blended,
            source_kind="message",
            source_id=str(ctx.message_id or uuid.uuid4()),
            detail={
                "input_tokens": counts.input_tokens,
                "output_tokens": counts.output_tokens,
                "cache_read_tokens": counts.cache_read_tokens,
                "cache_write_tokens": counts.cache_write_tokens,
                "unit_prices": {k: str(v) for k, v in unit_prices.items()},
            },
        )
        if ctx.message_id is not None:
            db.execute(
                update(AgentMessage)
                .where(AgentMessage.id == ctx.message_id)
                .values(
                    input_tokens=func.coalesce(AgentMessage.input_tokens, 0)
                    + counts.input_tokens,
                    output_tokens=func.coalesce(AgentMessage.output_tokens, 0)
                    + counts.output_tokens,
                    cache_read_tokens=func.coalesce(AgentMessage.cache_read_tokens, 0)
                    + counts.cache_read_tokens,
                    cache_write_tokens=func.coalesce(AgentMessage.cache_write_tokens, 0)
                    + counts.cache_write_tokens,
                )
            )
        db.commit()


async def _record(
    ctx: UsageContext | None,
    request: httpx.Request,
    request_model: str,
    response_model: str | None,
    usage: Any,
) -> None:
    if not isinstance(usage, dict):
        return
    if ctx is None:
        logger.warning("LLM call outside a usage context, not metered")
        return
    try:
        counts = _counts(usage, response_model or request_model, request)
        # Shielded, so a turn cancelled after the final chunk still lands its row.
        await asyncio.shield(
            asyncio.to_thread(_write, ctx, counts, response_model, request_model)
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Failed to write LLM usage")


class _TeeStream(httpx.AsyncByteStream):
    """Passes the SSE bytes through, keeps the last `usage` and the model."""

    def __init__(
        self,
        inner: httpx.AsyncByteStream,
        ctx: UsageContext | None,
        request: httpx.Request,
        request_model: str,
    ) -> None:
        self._inner = inner
        self._ctx = ctx
        self._request = request
        self._request_model = request_model
        self._buffer = b""
        self._usage: Any = None
        self._model: str | None = None
        self._recorded = False

    def _feed(self, chunk: bytes) -> None:
        self._buffer += chunk
        *lines, self._buffer = self._buffer.split(b"\n")
        for line in lines:
            self._line(line.strip())

    def _line(self, line: bytes) -> None:
        if not line.startswith(b"data:"):
            return
        payload = line[5:].strip()
        if not payload or payload == b"[DONE]":
            return
        try:
            data = json.loads(payload)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        if isinstance(data.get("model"), str):
            self._model = data["model"]
        if isinstance(data.get("usage"), dict):
            self._usage = data["usage"]

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._inner:
            self._feed(chunk)
            yield chunk

    async def aclose(self) -> None:
        try:
            await self._inner.aclose()
        finally:
            if not self._recorded:
                self._recorded = True
                self._line(self._buffer.strip())
                await _record(
                    self._ctx,
                    self._request,
                    self._request_model,
                    self._model,
                    self._usage,
                )


def _is_completion(request: httpx.Request) -> bool:
    return request.method == "POST" and request.url.path.endswith("/chat/completions")


def _with_usage_option(request: httpx.Request, body: dict[str, Any]) -> httpx.Request:
    options = body.get("stream_options")
    if isinstance(options, dict) and "include_usage" in options:
        return request
    body = {**body, "stream_options": {**(options or {}), "include_usage": True}}
    headers = {k: v for k, v in request.headers.items() if k != "content-length"}
    return httpx.Request(
        request.method,
        request.url,
        headers=headers,
        content=json.dumps(body).encode(),
        extensions=request.extensions,
    )


class MeteringTransport(httpx.AsyncBaseTransport):
    """Meters `POST .../chat/completions` and passes everything else through."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if not _is_completion(request):
            return await self._inner.handle_async_request(request)
        try:
            body = json.loads(request.content)
        except (ValueError, httpx.RequestNotRead):
            return await self._inner.handle_async_request(request)
        if not isinstance(body, dict):
            return await self._inner.handle_async_request(request)
        streaming = body.get("stream") is True
        if streaming:
            request = _with_usage_option(request, body)
            # The tee parses the wire bytes, so they must not be compressed.
            request.headers["accept-encoding"] = "identity"
        request_model = str(body.get("model", ""))
        ctx = current_usage_context()
        response = await self._inner.handle_async_request(request)
        if response.status_code >= httpx.codes.BAD_REQUEST:
            return response
        if streaming:
            return httpx.Response(
                response.status_code,
                headers=response.headers,
                stream=_TeeStream(response.stream, ctx, request, request_model),  # type: ignore[arg-type]
                extensions=response.extensions,
            )
        raw = b"".join([chunk async for chunk in response.stream])  # type: ignore[union-attr]
        await response.stream.aclose()  # type: ignore[union-attr]
        data = None
        with contextlib.suppress(ValueError):
            data = httpx.Response(
                response.status_code, headers=response.headers, content=raw
            ).json()
        if isinstance(data, dict):
            model = data.get("model")
            await _record(
                ctx,
                request,
                request_model,
                model if isinstance(model, str) else None,
                data.get("usage"),
            )
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            content=raw,
            extensions=response.extensions,
        )
