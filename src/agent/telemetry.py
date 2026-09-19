"""OpenTelemetry tracing for assistant turns, gated on the OTLP endpoint env var.

One process-wide, decide-once tracer provider owns a batch processor and the
OTLP/HTTP protobuf exporter, and turns on pydantic-ai's built-in
instrumentation. `turn_events` opens one `turn` span per assistant reply,
carrying the session and message id, so the agent, model request and tool
spans hang beneath it.

The gate is the standard `OTEL_EXPORTER_OTLP_ENDPOINT` (or the traces-specific
`OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`): unset or empty means nothing is
configured, no provider is built and no span exists. The global OpenTelemetry
tracer provider is never touched; pydantic-ai and the turn span receive this
provider explicitly. The SDK's own atexit hook flushes the batch on process
exit, so a local-mode CLI run loses nothing.

`TURN_SPAN_NAME` and the two attribute keys are the contract scada phase 2
ingests against: the turn span is the one named `turn`, its session and message
id denormalized onto it.
"""

import contextlib
import os
from contextlib import AbstractContextManager

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.trace import Span
from pydantic_ai import Agent
from pydantic_ai.agent import InstrumentationSettings

TURN_SPAN_NAME = "turn"
ATTR_SESSION_ID = "pypsa_app.session_id"
ATTR_MESSAGE_ID = "pypsa_app.message_id"
ATTR_SUBAGENT_NAME = "pypsa_app.subagent_name"
ATTR_CALL_ID = "pypsa_app.dispatch_call_id"
TRACER_NAME = "pypsa_app.agent"

_DEFAULT_SERVICE_NAME = "pypsa-app"


class _State:
    """Process-wide, decide-once singleton, held on one instance so the module
    functions mutate its fields instead of rebinding module globals.

    `decided` records that the environment has been read; `provider` is the
    result (``None`` means tracing is off).
    """

    decided: bool = False
    provider: TracerProvider | None = None


_state = _State()


def _endpoint_set() -> bool:
    """Whether the standard OTLP endpoint env var (either form) is non-empty."""
    return bool(
        os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
        or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    )


def configure(exporter: SpanExporter | None = None) -> TracerProvider | None:
    """Decide once whether to trace, then always return that decision.

    The first call reads the environment (or takes an injected exporter as the
    test seam) and builds the provider; every later call returns the same
    result without re-reading anything. With no exporter and no OTLP endpoint
    set, tracing is off: nothing is installed and `None` is remembered.
    """
    if _state.decided:
        return _state.provider
    if exporter is None:
        if not _endpoint_set():
            _state.decided = True
            _state.provider = None
            return None
        # With no args the exporter reads the endpoint env var itself.
        exporter = OTLPSpanExporter()
    service_name = os.environ.get("OTEL_SERVICE_NAME") or _DEFAULT_SERVICE_NAME
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(BatchSpanProcessor(exporter))
    Agent.instrument_all(
        InstrumentationSettings(
            tracer_provider=provider,
            include_content=True,
            include_binary_content=True,
            include_model_request_parameters=True,
        )
    )
    # Record the decision only once it is durable: if building the provider
    # raised (a misconfigured exporter env), the next turn retries and fails
    # loudly instead of silently running untraced for the process lifetime.
    _state.provider = provider
    _state.decided = True
    return provider


def turn_span(
    session_id: str,
    message_id: str,
    *,
    subagent_name: str | None = None,
    call_id: str | None = None,
) -> AbstractContextManager[Span]:
    """The per-turn parent span, or a no-op when tracing is off.

    Unconfigured, this is `nullcontext(INVALID_SPAN)`, whose `record_exception`
    and `set_status` are no-ops, so the turn loop needs no configured/off
    branch. Configured, it starts and makes current the `turn` span carrying
    the session and message ids. `subagent_name` and `call_id` are set only
    when a subagent turn passes them, denormalizing the dispatch onto the
    span rather than requiring a join against the dispatching turn's own.
    """
    if _state.provider is None:
        return contextlib.nullcontext(trace.INVALID_SPAN)
    tracer = _state.provider.get_tracer(TRACER_NAME)
    attributes: dict[str, str] = {
        ATTR_SESSION_ID: session_id,
        ATTR_MESSAGE_ID: message_id,
    }
    if subagent_name is not None:
        attributes[ATTR_SUBAGENT_NAME] = subagent_name
    if call_id is not None:
        attributes[ATTR_CALL_ID] = call_id
    return tracer.start_as_current_span(TURN_SPAN_NAME, attributes=attributes)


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
    _state.decided = False
