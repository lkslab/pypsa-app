"""OpenTelemetry tracing for assistant turns, gated on the telemetry level.

One process-wide, decide-once tracer provider owns a batch processor and the
OTLP/HTTP protobuf exporter, and turns on pydantic-ai's built-in
instrumentation. `turn_events` opens one `turn` span per assistant reply,
carrying the session and message id, so the agent, model request and tool
spans hang beneath it.

`TELEMETRY_LEVEL` decides what leaves: `off` (the default) builds nothing
whatever the endpoint or an injected exporter say, `metadata` exports span
names, timings, token counts, tool names and salted user and project hashes
but no content, `content` also exports prompts, tool arguments and results.
Unless `off`, the gate is the standard `OTEL_EXPORTER_OTLP_ENDPOINT` (or
the traces-specific `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`): unset or empty means
nothing is configured, no provider is built and no span exists. The global
OpenTelemetry tracer provider is never touched; pydantic-ai and the turn span
receive this provider explicitly. The SDK's own atexit hook flushes the batch on process
exit, so a local-mode CLI run loses nothing.

`TURN_SPAN_NAME` and the two attribute keys are the contract tools/testbench
ingests against: the turn span is the one named `turn`, its session and message
id denormalized onto it, with the user and project hashes alongside.
"""

import contextlib
import hashlib
import hmac
import os
import uuid
from collections.abc import Iterator
from contextlib import AbstractContextManager
from typing import Literal

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.trace import Span, StatusCode
from pydantic_ai import Agent
from pydantic_ai.agent import InstrumentationSettings

from pypsa_app.backend.settings import settings

TURN_SPAN_NAME = "turn"
ATTR_SESSION_ID = "pypsa_app.session_id"
ATTR_MESSAGE_ID = "pypsa_app.message_id"
ATTR_ROLE = "pypsa_app.role"
ATTR_USER_HASH = "pypsa_app.user_hash"
ATTR_PROJECT_HASH = "pypsa_app.project_hash"
TRACER_NAME = "pypsa_app.agent"

_DEFAULT_SERVICE_NAME = "pypsa-app"

Level = Literal["off", "metadata", "content"]


class _State:
    """Process-wide, decide-once singleton, held on one instance so the module
    functions mutate its fields instead of rebinding module globals.

    `decided` records that the environment has been read; `provider` is the
    result (``None`` means tracing is off); `level` is the level it was
    decided at.
    """

    decided: bool = False
    provider: TracerProvider | None = None
    level: Level = "off"


_state = _State()


def _endpoint_set() -> bool:
    """Whether the standard OTLP endpoint env var (either form) is non-empty."""
    return bool(
        os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
        or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    )


def hash_id(value: uuid.UUID) -> str:
    """Keyed hash of an id: HMAC-SHA256 under the instance salt, 32 hex chars."""
    salt = settings.telemetry_salt
    if salt is None or not salt.get_secret_value():
        msg = "hash_id needs TELEMETRY_SALT"
        raise RuntimeError(msg)
    key = salt.get_secret_value().encode()
    return hmac.new(key, str(value).encode(), hashlib.sha256).hexdigest()[:32]


def configure(
    exporter: SpanExporter | None = None, level: Level | None = None
) -> TracerProvider | None:
    """Decide once whether to trace, then always return that decision.

    The first call reads the environment (or takes an injected exporter as the
    test seam) and builds the provider; every later call returns the same
    result without re-reading anything. `level` defaults to the setting. At
    `off` nothing is built and `None` is remembered, whatever the endpoint or
    an injected exporter say. With no exporter and no OTLP endpoint set,
    tracing is off too.
    """
    if _state.decided:
        return _state.provider
    if level is None:
        level = settings.telemetry_level
    if level == "off":
        _state.decided = True
        _state.provider = None
        _state.level = "off"
        return None
    if exporter is None:
        if not _endpoint_set():
            _state.decided = True
            _state.provider = None
            _state.level = "off"
            return None
        # With no args the exporter reads the endpoint env var itself.
        exporter = OTLPSpanExporter()
    service_name = os.environ.get("OTEL_SERVICE_NAME") or _DEFAULT_SERVICE_NAME
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(BatchSpanProcessor(exporter))
    content = level == "content"
    Agent.instrument_all(
        InstrumentationSettings(
            tracer_provider=provider,
            include_content=content,
            include_binary_content=content,
            include_model_request_parameters=content,
        )
    )
    # Record the decision only once it is durable: if building the provider
    # raised (a misconfigured exporter env), the next turn retries and fails
    # loudly instead of silently running untraced for the process lifetime.
    _state.provider = provider
    _state.level = level
    _state.decided = True
    return provider


def turn_span(
    session_id: str, message_id: str, user_id: uuid.UUID, project_id: uuid.UUID
) -> AbstractContextManager[Span]:
    """The per-turn parent span, or a no-op when tracing is off.

    Unconfigured, this is `nullcontext(INVALID_SPAN)`, whose `record_exception`
    and `set_status` are no-ops, so the turn loop needs no configured/off
    branch. Configured, it starts and makes current the `turn` span carrying
    the raw session and message ids (random UUIDs the console joins on) and
    the salted user and project hashes.
    """
    if _state.provider is None:
        return contextlib.nullcontext(trace.INVALID_SPAN)
    tracer = _state.provider.get_tracer(TRACER_NAME)
    attributes: dict[str, str] = {
        ATTR_SESSION_ID: session_id,
        ATTR_MESSAGE_ID: message_id,
        ATTR_ROLE: "chat",
        ATTR_USER_HASH: hash_id(user_id),
        ATTR_PROJECT_HASH: hash_id(project_id),
    }
    return tracer.start_as_current_span(TURN_SPAN_NAME, attributes=attributes)


@contextlib.contextmanager
def role_span(role: str) -> Iterator[Span]:
    """A span for one non-turn model call tagged with its role, or a no-op
    when tracing is off (same shape as `turn_span`). A failure escaping the
    block goes through `record_error`, so below `content` no message leaves."""
    if _state.provider is None:
        yield trace.INVALID_SPAN
        return
    tracer = _state.provider.get_tracer(TRACER_NAME)
    with tracer.start_as_current_span(
        role,
        attributes={ATTR_ROLE: role},
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except Exception as exc:
            record_error(span, exc)
            raise


def record_error(span: Span, exc: BaseException) -> None:
    """Mark the turn span failed, recording the exception only at `content`."""
    if _state.level == "content":
        span.record_exception(exc)
        span.set_status(StatusCode.ERROR)
        return
    span.set_status(StatusCode.ERROR)
    span.add_event("exception", {"exception.type": type(exc).__qualname__})


def reset() -> None:
    """Tear the singleton down and forget the decision (tests only).

    Turns pydantic-ai instrumentation off, shuts any provider down (flushing
    its batch), and forgets the decision so the next `configure()` decides
    again against the current environment.
    """
    Agent.instrument_all(False)  # noqa: FBT003 pydantic-ai's off switch is a bool
    if _state.provider is not None:
        _state.provider.shutdown()
    _state.provider = None
    _state.level = "off"
    _state.decided = False
