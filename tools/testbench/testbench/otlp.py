"""Decode OTLP/HTTP protobuf trace export bodies into flat span records."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
    from opentelemetry.proto.trace.v1.trace_pb2 import Span


class OtlpDecodeError(Exception):
    """An OTLP/HTTP request body is not a valid `ExportTraceServiceRequest`."""


@dataclass(frozen=True, slots=True)
class SpanRecord:
    """One flattened OTLP span, as it moves through `SpanStore`.

    `session_id`/`message_id` are `None` fresh off the wire; the store fills
    them in at ingest (or read-back) time.
    """

    span_id: str
    trace_id: str
    parent_span_id: str | None
    name: str
    kind: int
    status_code: int
    status_message: str | None
    start_ns: int
    end_ns: int
    attributes: dict[str, Any]
    resource: dict[str, Any]
    scope: str | None
    session_id: str | None
    message_id: str | None


def decode_traces(payload: bytes) -> list[SpanRecord]:
    """Parse an OTLP/HTTP export body into one flat `SpanRecord` per span.

    Raises `OtlpDecodeError` when `payload` is not a valid
    `ExportTraceServiceRequest`.
    """
    request = ExportTraceServiceRequest()
    try:
        request.ParseFromString(payload)
    except DecodeError as exc:
        msg = f"malformed OTLP trace payload: {exc}"
        raise OtlpDecodeError(msg) from exc

    records: list[SpanRecord] = []
    for resource_span in request.resource_spans:
        resource = _decode_attributes(resource_span.resource.attributes)
        for scope_span in resource_span.scope_spans:
            scope = scope_span.scope.name or None
            records.extend(
                _decode_span(span, resource=resource, scope=scope)
                for span in scope_span.spans
            )
    return records


def _decode_span(
    span: Span, *, resource: dict[str, Any], scope: str | None
) -> SpanRecord:
    return SpanRecord(
        span_id=span.span_id.hex(),
        trace_id=span.trace_id.hex(),
        parent_span_id=_hex_or_none(span.parent_span_id),
        name=span.name,
        kind=span.kind,
        status_code=span.status.code,
        status_message=span.status.message or None,
        start_ns=span.start_time_unix_nano,
        end_ns=span.end_time_unix_nano,
        attributes=_decode_attributes(span.attributes),
        resource=resource,
        scope=scope,
        session_id=None,
        message_id=None,
    )


def _hex_or_none(raw: bytes) -> str | None:
    return raw.hex() or None


def _decode_attributes(attributes: Iterable[KeyValue]) -> dict[str, Any]:
    return {kv.key: _decode_value(kv.value) for kv in attributes}


def _decode_value(value: AnyValue) -> Any:
    """One `AnyValue`'s populated oneof branch, as a plain Python value.

    The scalar branches (string/bool/int/double) share one field-name lookup;
    only the composite and binary branches need their own decoding.
    """
    which = value.WhichOneof("value")
    if which is None:
        return None
    if which == "array_value":
        return [_decode_value(item) for item in value.array_value.values]
    if which == "kvlist_value":
        return _decode_attributes(value.kvlist_value.values)
    if which == "bytes_value":
        return base64.b64encode(value.bytes_value).decode("ascii")
    return getattr(value, which)
