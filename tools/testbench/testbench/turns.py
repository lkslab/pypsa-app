"""Turns, the span tree and span detail: read models assembled from the store.

A `Turn` is one assistant message row joined to the trace whose `turn` span
carries that message's id (the `TURN_SPAN_NAME`/`ATTR_MESSAGE_ID` contract in
`store.py`). `build_tree` nests a session's spans by `parent_span_id` for the
console's trace view; `span_detail` decodes the subset of one span's
attributes that pydantic-ai serialized as JSON.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from testbench.schemas import SpanDetail, SpanNode, Turn, TurnUsage
from testbench.sessions import parse_app_datetime

if TYPE_CHECKING:
    from collections.abc import Callable

    from testbench.otlp import SpanRecord

logger = logging.getLogger(__name__)

JSON_ATTRIBUTES: frozenset[str] = frozenset(
    {
        "gen_ai.system_instructions",
        "gen_ai.input.messages",
        "gen_ai.output.messages",
        "gen_ai.tool.definitions",
        "model_request_parameters",
        "pydantic_ai.all_messages",
        "gen_ai.tool.call.arguments",
        "gen_ai.tool.call.result",
        "final_result",
    }
)

_OPERATION_ATTR = "gen_ai.operation.name"
_CHAT_OPERATION = "chat"
_TOOL_OPERATION = "execute_tool"
_MODEL_ATTR = "gen_ai.request.model"
_TOOL_NAME_ATTR = "gen_ai.tool.name"
_AGENT_NAME_ATTR = "gen_ai.agent.name"
_INPUT_TOKENS_ATTR = "gen_ai.usage.input_tokens"
_OUTPUT_TOKENS_ATTR = "gen_ai.usage.output_tokens"
_CACHE_READ_ATTR = "gen_ai.usage.cache_read.input_tokens"
_CACHE_WRITE_ATTR = "gen_ai.usage.cache_creation.input_tokens"
_JSON_SCHEMA_ATTR = "logfire.json_schema"
_SUBMIT_BUNDLE_TOOL = "submit_bundle"
_ERROR_STATUS_CODE = 2


def _ns_to_datetime(nanoseconds: int) -> datetime:
    return datetime.fromtimestamp(nanoseconds / 1e9, tz=UTC)


def _duration_ms(span: SpanRecord) -> float:
    return (span.end_ns - span.start_ns) / 1e6


def _row_text(row: dict[str, Any]) -> str:
    """A message row's text parts, joined with a newline, in order."""
    parts: list[dict[str, Any]] = row.get("parts", {}).get("parts", [])
    return "\n".join(str(p.get("text", "")) for p in parts if p.get("type") == "text")


def _kind_and_user_text(
    preceding: dict[str, Any] | None,
) -> tuple[Literal["user", "resume", "unknown"], str | None]:
    """The assistant row's `kind` and `user_text`, from the row before it.

    `user` for a preceding user row, `resume` for a preceding event row (the
    text of that event), `unknown` with no user text when there is no
    preceding row at all.
    """
    if preceding is None:
        return "unknown", None
    role = preceding.get("role")
    if role == "user":
        return "user", _row_text(preceding)
    if role == "event":
        return "resume", _row_text(preceding)
    return "unknown", None


def _trace_stats(spans: list[SpanRecord]) -> tuple[TurnUsage, list[str], bool]:
    """Usage summed over every `chat` span, tool names in start order, bundle flag."""
    input_tokens = 0
    output_tokens = 0
    cache_read_tokens = 0
    cache_write_tokens = 0
    for span in spans:
        if span.attributes.get(_OPERATION_ATTR) != _CHAT_OPERATION:
            continue
        input_tokens += int(span.attributes.get(_INPUT_TOKENS_ATTR) or 0)
        output_tokens += int(span.attributes.get(_OUTPUT_TOKENS_ATTR) or 0)
        cache_read_tokens += int(span.attributes.get(_CACHE_READ_ATTR) or 0)
        cache_write_tokens += int(span.attributes.get(_CACHE_WRITE_ATTR) or 0)

    tool_spans = sorted(
        (
            span
            for span in spans
            if span.attributes.get(_OPERATION_ATTR) == _TOOL_OPERATION
        ),
        key=lambda span: span.start_ns,
    )
    tool_names = [str(span.attributes.get(_TOOL_NAME_ATTR, "")) for span in tool_spans]
    bundle_submitted = any(
        span.attributes.get(_TOOL_NAME_ATTR) == _SUBMIT_BUNDLE_TOOL
        for span in tool_spans
    )

    usage = TurnUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
    )
    return usage, tool_names, bundle_submitted


def _empty_usage() -> TurnUsage:
    return TurnUsage(
        input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0
    )


@dataclass(frozen=True, slots=True)
class _TurnIdentity:
    """The app-row-derived half of a `Turn`, independent of any span join."""

    session_id: str
    message_id: str
    kind: Literal["user", "resume", "unknown"]
    user_text: str | None
    assistant_text: str | None
    status: str | None
    created_at: datetime | None


def _turn_from_span(
    identity: _TurnIdentity, turn_span: SpanRecord, trace_spans: list[SpanRecord]
) -> Turn:
    """A `Turn` joined to its trace: wall time, usage, tool stats from `trace_spans`."""
    usage, tool_names, bundle_submitted = _trace_stats(trace_spans)
    return Turn(
        session_id=identity.session_id,
        message_id=identity.message_id,
        kind=identity.kind,
        user_text=identity.user_text,
        assistant_text=identity.assistant_text,
        status=identity.status,
        created_at=identity.created_at,
        trace_id=turn_span.trace_id,
        started_at=_ns_to_datetime(turn_span.start_ns),
        wall_ms=round(_duration_ms(turn_span)),
        usage=usage,
        tool_calls=len(tool_names),
        tool_names=tool_names,
        bundle_submitted=bundle_submitted,
        error=turn_span.status_code == _ERROR_STATUS_CODE,
    )


def _turn_without_span(identity: _TurnIdentity) -> Turn:
    """A `Turn` for an app row whose message id no span has claimed yet."""
    return Turn(
        session_id=identity.session_id,
        message_id=identity.message_id,
        kind=identity.kind,
        user_text=identity.user_text,
        assistant_text=identity.assistant_text,
        status=identity.status,
        created_at=identity.created_at,
        trace_id=None,
        started_at=None,
        wall_ms=None,
        usage=_empty_usage(),
        tool_calls=0,
        tool_names=[],
        bundle_submitted=False,
        error=False,
    )


def _build_app_turn(
    *,
    fallback_session_id: str,
    message_id: str,
    kind: Literal["user", "resume", "unknown"],
    user_text: str | None,
    row: dict[str, Any],
    turn_span: SpanRecord | None,
    spans_by_message: Callable[[str], list[SpanRecord]],
) -> Turn:
    """One `Turn` for an assistant row the app listed, span-joined when possible."""
    identity = _TurnIdentity(
        session_id=(turn_span.session_id if turn_span else None) or fallback_session_id,
        message_id=message_id,
        kind=kind,
        user_text=user_text,
        assistant_text=_row_text(row),
        status=row.get("status"),
        created_at=parse_app_datetime(row.get("created_at")),
    )
    if turn_span is None:
        return _turn_without_span(identity)
    return _turn_from_span(identity, turn_span, spans_by_message(message_id))


def _build_unknown_turn(
    span: SpanRecord, spans_by_message: Callable[[str], list[SpanRecord]]
) -> Turn:
    """A `turn` span the app never listed: still a `Turn`, `kind="unknown"`."""
    message_id = span.message_id or ""
    identity = _TurnIdentity(
        session_id=span.session_id or "",
        message_id=message_id,
        kind="unknown",
        user_text=None,
        assistant_text=None,
        status=None,
        created_at=None,
    )
    return _turn_from_span(identity, span, spans_by_message(message_id))


def build_turns(
    messages: list[dict[str, Any]] | None,
    turn_spans: list[SpanRecord],
    spans_by_message: Callable[[str], list[SpanRecord]],
) -> list[Turn]:
    """One `Turn` per assistant row the app lists, plus one per unmatched `turn` span.

    Order is the app's message order, then unmatched spans by `started_at`. A
    `None` `messages` (app unreachable) degrades to span-only turns.
    """
    fallback_session_id = next(
        (span.session_id for span in turn_spans if span.session_id), ""
    )
    turn_span_by_message = {
        span.message_id: span for span in turn_spans if span.message_id is not None
    }

    rows = messages or []
    used_message_ids: set[str] = set()
    turns: list[Turn] = []
    for index, row in enumerate(rows):
        if row.get("role") != "assistant":
            continue
        message_id = str(row["id"])
        preceding = rows[index - 1] if index > 0 else None
        kind, user_text = _kind_and_user_text(preceding)
        used_message_ids.add(message_id)
        turns.append(
            _build_app_turn(
                fallback_session_id=fallback_session_id,
                message_id=message_id,
                kind=kind,
                user_text=user_text,
                row=row,
                turn_span=turn_span_by_message.get(message_id),
                spans_by_message=spans_by_message,
            )
        )

    unmatched = sorted(
        (
            span
            for span in turn_spans
            if span.message_id is not None and span.message_id not in used_message_ids
        ),
        key=lambda span: span.start_ns,
    )
    turns.extend(_build_unknown_turn(span, spans_by_message) for span in unmatched)
    return turns


def _span_node(span: SpanRecord, children: list[SpanNode]) -> SpanNode:
    return SpanNode(
        span_id=span.span_id,
        parent_span_id=span.parent_span_id,
        name=span.name,
        operation=span.attributes.get(_OPERATION_ATTR),
        kind=span.kind,
        status_code=span.status_code,
        start_ns=span.start_ns,
        end_ns=span.end_ns,
        duration_ms=_duration_ms(span),
        model=span.attributes.get(_MODEL_ATTR),
        tool_name=span.attributes.get(_TOOL_NAME_ATTR),
        agent_name=span.attributes.get(_AGENT_NAME_ATTR),
        input_tokens=span.attributes.get(_INPUT_TOKENS_ATTR),
        output_tokens=span.attributes.get(_OUTPUT_TOKENS_ATTR),
        children=children,
    )


def span_summary(span: SpanRecord) -> SpanNode:
    """One span's `SpanNode` alone, no children - the live stream's per-span frames."""
    return _span_node(span, [])


def build_tree(spans: list[SpanRecord]) -> list[SpanNode]:
    """Nest `spans` by `parent_span_id`; a span whose parent is missing is a root.

    Lets a partially ingested trace still render instead of vanishing. Roots
    and each span's children are ordered by `start_ns`.
    """
    known_ids = {span.span_id for span in spans}
    children_by_parent: dict[str | None, list[SpanRecord]] = defaultdict(list)
    for span in spans:
        parent = span.parent_span_id
        if parent is not None and parent not in known_ids:
            parent = None
        children_by_parent[parent].append(span)

    for group in children_by_parent.values():
        group.sort(key=lambda span: span.start_ns)

    def build(span: SpanRecord) -> SpanNode:
        return _span_node(
            span, [build(child) for child in children_by_parent.get(span.span_id, [])]
        )

    return [build(span) for span in children_by_parent.get(None, [])]


def _json_attribute_names(span: SpanRecord) -> frozenset[str]:
    """`JSON_ATTRIBUTES` plus the keys named in the span's `logfire.json_schema`."""
    schema_raw = span.attributes.get(_JSON_SCHEMA_ATTR)
    if not isinstance(schema_raw, str):
        return JSON_ATTRIBUTES
    try:
        schema = json.loads(schema_raw)
    except json.JSONDecodeError:
        return JSON_ATTRIBUTES
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(properties, dict):
        return JSON_ATTRIBUTES
    return JSON_ATTRIBUTES | frozenset(properties)


def _decoded_attributes(span: SpanRecord) -> dict[str, Any]:
    """`span.attributes`, JSON-decoding the names `_json_attribute_names` picks out.

    A value that fails to decode (or isn't a string) is kept as-is - the
    fallback the spec calls for.
    """
    names = _json_attribute_names(span)
    decoded: dict[str, Any] = {}
    for key, value in span.attributes.items():
        if key in names and isinstance(value, str):
            try:
                decoded[key] = json.loads(value)
            except json.JSONDecodeError:
                decoded[key] = value
        else:
            decoded[key] = value
    return decoded


def span_detail(span: SpanRecord) -> SpanDetail:
    """One span's full detail, with its JSON-carrying attributes decoded."""
    return SpanDetail(
        span_id=span.span_id,
        parent_span_id=span.parent_span_id,
        name=span.name,
        operation=span.attributes.get(_OPERATION_ATTR),
        kind=span.kind,
        status_code=span.status_code,
        start_ns=span.start_ns,
        end_ns=span.end_ns,
        duration_ms=_duration_ms(span),
        model=span.attributes.get(_MODEL_ATTR),
        tool_name=span.attributes.get(_TOOL_NAME_ATTR),
        agent_name=span.attributes.get(_AGENT_NAME_ATTR),
        input_tokens=span.attributes.get(_INPUT_TOKENS_ATTR),
        output_tokens=span.attributes.get(_OUTPUT_TOKENS_ATTR),
        session_id=span.session_id,
        message_id=span.message_id,
        trace_id=span.trace_id,
        status_message=span.status_message,
        scope=span.scope,
        attributes=_decoded_attributes(span),
        resource=span.resource,
    )
