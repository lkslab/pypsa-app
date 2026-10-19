"""The turn-event wire vocabulary, covering JSON round-trips, rejections and OpenAPI."""

import typing
import uuid

import pytest
from pydantic import BaseModel, ValidationError

from pypsa_app.backend.main import create_app
from pypsa_app.backend.schemas.agent import TextPart
from pypsa_app.backend.schemas.turn_events import (
    WIRE_EVENT,
    DoneEvent,
    FailureEvent,
    PartEvent,
    SnapshotEvent,
    TextDeltaEvent,
    TitleEvent,
    ToolResultEvent,
    UsageEvent,
    WireEvent,
)
from pypsa_app.backend.settings import Settings

_PART = TextPart(type="text", text="hi")

EVENTS: list[BaseModel] = [
    SnapshotEvent(parts=[_PART]),
    TextDeltaEvent(delta="a"),
    PartEvent(index=2, part=_PART),
    ToolResultEvent(id="t1", summary="ok", touched=["runs", "workdir"]),
    UsageEvent(
        input_tokens=1, output_tokens=2, cache_read_tokens=3, cache_write_tokens=4
    ),
    TitleEvent(session_title="s", project_name=None, project_id=uuid.uuid4()),
    FailureEvent(kind="provider", message="boom", status=502),
    FailureEvent(kind="budget", message="out"),
    DoneEvent(outcome="complete"),
]


@pytest.mark.parametrize("event", EVENTS, ids=lambda e: type(e).__name__)
def test_event_round_trips_through_the_union(event: BaseModel) -> None:
    parsed = WIRE_EVENT.validate_json(event.model_dump_json())
    assert parsed == event
    assert type(parsed) is type(event)


def test_every_event_class_is_covered() -> None:
    union = typing.get_args(WireEvent.__value__)[0]
    assert {type(e) for e in EVENTS} == set(typing.get_args(union))


def test_unknown_event_is_rejected() -> None:
    with pytest.raises(ValidationError):
        WIRE_EVENT.validate_json('{"event": "nope"}')


def test_unknown_outcome_is_rejected() -> None:
    with pytest.raises(ValidationError):
        WIRE_EVENT.validate_json('{"event": "done", "outcome": "exploded"}')


def test_openapi_publishes_the_vocabulary() -> None:
    spec = create_app(Settings(mode="local")).openapi()
    schemas = spec["components"]["schemas"]
    for name in (
        "SnapshotEvent",
        "TextDeltaEvent",
        "PartEvent",
        "ToolResultEvent",
        "UsageEvent",
        "TitleEvent",
        "FailureEvent",
        "DoneEvent",
        "WireEvent",
        "Resource",
    ):
        assert name in schemas, name
    path = spec["paths"]["/api/v1/agent/sessions/{session_id}/events"]
    ok = path["get"]["responses"]["200"]
    assert ok["content"]["text/event-stream"]["schema"]["$ref"] == (
        "#/components/schemas/WireEvent"
    )
