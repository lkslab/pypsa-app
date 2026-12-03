"""Agent message part validation."""

import json
import warnings
from uuid import UUID

import pytest
from pydantic import ValidationError

from pypsa_app.backend.agent.events import _build_part
from pypsa_app.backend.schemas.agent import (
    AgentMessageCreate,
    AgentMessageParts,
    AgentMessageResponse,
    AgentSessionCreate,
    AgentSessionUpdate,
    AgentSessionView,
    ChartPart,
)
from pypsa_app.backend.schemas.directive import (
    chart_directive,
    definition_payload,
    parse_leaf_lines,
)
from pypsa_app.backend.schemas.turn import (
    ModelConfig,
    ProjectDirInfo,
    SummaryEntry,
)
from pypsa_app.backend.services.charts.definition import parse_definition


def test_tool_call_part_roundtrips_delegation_tags() -> None:
    raw = {
        "version": 1,
        "parts": [
            {
                "type": "tool-call",
                "id": "c1",
                "name": "read_file",
                "args": {},
                "summary": "",
                "agent": "diagnostician",
                "parent_id": "p1",
            },
            {"type": "tool-call", "id": "c2", "name": "x", "args": {}, "summary": ""},
        ],
    }
    dumped = AgentMessageParts.model_validate(raw).model_dump(mode="json")
    tagged, bare = dumped["parts"]
    assert (tagged["agent"], tagged["parent_id"]) == ("diagnostician", "p1")
    assert bare["agent"] is None
    assert bare["parent_id"] is None


def test_parts_roundtrip() -> None:
    raw = {
        "version": 1,
        "parts": [
            {"type": "text", "text": "hello"},
            {
                "type": "tool-call",
                "id": "t1",
                "name": "list_networks",
                "args": {},
                "summary": "2 networks",
            },
        ],
    }
    parsed = AgentMessageParts.model_validate(raw)
    assert parsed.parts[1].name == "list_networks"


def test_unknown_part_type_rejected() -> None:
    with pytest.raises(ValidationError):
        AgentMessageParts.model_validate({"version": 1, "parts": [{"type": "bogus"}]})


def test_change_card_part_roundtrip() -> None:
    raw = {
        "version": 1,
        "parts": [
            {
                "type": "change-card",
                "files": [
                    {
                        "path": "config.yaml",
                        "status": "modified",
                        "additions": 3,
                        "deletions": 1,
                    },
                    {
                        "path": "data.bin",
                        "status": "added",
                        "additions": None,
                        "deletions": None,
                    },
                ],
                "from_tree": "a" * 40,
                "to_tree": "b" * 40,
            }
        ],
    }
    parsed = AgentMessageParts.model_validate(raw)
    card = parsed.parts[0]
    assert card.type == "change-card"
    assert card.from_tree == "a" * 40
    assert card.files[0].path == "config.yaml"
    assert card.files[1].additions is None


def test_model_config_rejects_extras() -> None:
    with pytest.raises(ValidationError):
        ModelConfig.model_validate(
            {"model": "claude", "base_url": "http://llm", "bogus_field": "nope"}
        )


def test_project_dir_info_rejects_extras() -> None:
    with pytest.raises(ValidationError):
        ProjectDirInfo.model_validate(
            {"project_id": "p1", "workdir": "/data/p1", "bogus_field": "nope"}
        )


def test_agent_session_schemas_carry_no_instructions() -> None:
    body = AgentSessionCreate.model_validate(
        {"project_id": "6f1c2a40-0000-4000-8000-000000000001", "instructions": "x"}
    )
    assert not hasattr(body, "instructions")
    assert "instructions" not in AgentSessionCreate.model_fields
    assert "instructions" not in AgentSessionUpdate.model_fields
    assert "instructions" not in AgentSessionView.model_fields


def test_chart_part_roundtrip() -> None:
    raw = {
        "version": 1,
        "parts": [
            {
                "type": "chart",
                "project_id": "8a3a2e6e-0000-0000-0000-000000000001",
                "definition": {
                    "source": "statistics",
                    "form": "bar",
                    "query": {"metric": "optimal_capacity"},
                    "networks": ["n1"],
                },
                "title": "Capacity",
                # Parts stored before `directive` was dropped still load.
                "directive": '::chart{source="statistics" networks=\'["n1"]\'}',
            }
        ],
    }
    part = AgentMessageParts.model_validate(raw).parts[0]
    assert part.type == "chart"
    assert part.definition.source == "statistics"
    assert part.title == "Capacity"


def test_clone_ref_part_roundtrip() -> None:
    raw = {
        "version": 1,
        "parts": [
            {
                "type": "clone-ref",
                "project_id": "8a3a2e6e-0000-0000-0000-000000000000",
                "name": "workflow clone",
                "status": "failed",
                "error": "boom",
                "started_at": "2026-01-01T00:00:00",
                "finished_at": "2026-01-01T00:05:00",
            }
        ],
    }
    parsed = AgentMessageParts.model_validate(raw)
    part = parsed.parts[0]
    assert part.type == "clone-ref"
    assert str(part.project_id) == "8a3a2e6e-0000-0000-0000-000000000000"
    assert part.name == "workflow clone"
    assert part.status == "failed"
    assert part.error == "boom"
    assert part.finished_at is not None


def test_agent_message_response_cache_tokens_default_to_null() -> None:
    response = AgentMessageResponse.model_validate(
        {
            "id": "8a3a2e6e-0000-0000-0000-000000000000",
            "role": "assistant",
            "parts": {"version": 1, "parts": []},
            "status": "complete",
            "parts_seq": "0-0",
            "active": True,
            "created_at": "2026-01-01T00:00:00",
        }
    )
    assert response.cache_read_tokens is None
    assert response.cache_write_tokens is None
    dumped = response.model_dump(mode="json")
    assert dumped["cache_read_tokens"] is None
    assert dumped["cache_write_tokens"] is None


def test_a_summary_entry_rejects_extras() -> None:
    with pytest.raises(ValidationError):
        SummaryEntry.model_validate({"content": "x", "extra": 1})


def test_ask_and_answer_parts_roundtrip() -> None:
    raw = {
        "version": 1,
        "parts": [
            {
                "type": "ask",
                "questions": [
                    {
                        "kind": "choice",
                        "key": "sectors",
                        "question": "Which sectors?",
                        "hint": None,
                        "options": [
                            {"value": "power", "label": "Power", "default": True}
                        ],
                        "multiple": False,
                        "id": "q1",
                        "position": 1,
                        "total": 14,
                    },
                    {
                        "kind": "number",
                        "key": "x",
                        "question": "How many?",
                        "hint": None,
                        "presets": [{"value": 1.5, "tag": "low"}],
                        "unit": "EUR",
                        "id": "q2",
                        "position": None,
                        "total": None,
                    },
                    {
                        "kind": "text",
                        "key": "y",
                        "question": "Why?",
                        "hint": None,
                        "readings": ["a"],
                        "id": "q3",
                        "position": None,
                        "total": None,
                    },
                ],
            },
            {
                "type": "answer",
                "question_id": "q1",
                "key": "sectors",
                "values": ["power"],
            },
        ],
    }
    dumped = AgentMessageParts.model_validate(raw).model_dump(mode="json")
    ask, answer = dumped["parts"]
    assert [q["kind"] for q in ask["questions"]] == ["choice", "number", "text"]
    assert ask["questions"][0]["options"][0]["detail"] is None
    assert ask["questions"][1]["fields"] == []
    assert answer["values"] == ["power"]


def test_message_create_allows_blank_content_with_answers() -> None:
    body = AgentMessageCreate.model_validate(
        {"content": "", "answers": [{"question_id": "q1", "values": ["a"]}]}
    )
    assert body.answers[0].question_id == "q1"


def _chart_part(definition: dict) -> ChartPart:
    return ChartPart(
        type="chart",
        project_id=UUID("8a3a2e6e-0000-0000-0000-000000000001"),
        definition=parse_definition(definition),
        title="Capacity",
    )


def test_chart_part_dumps_query_and_marks_as_set() -> None:
    """The dump matches what `chart_directive` reads, as the client copies it."""
    part = _chart_part(
        {
            "source": "statistics",
            "form": "duration_curve",
            "query": {"metric": "optimal_capacity"},
            "networks": ["n1"],
            "marks": {"mean": True},
        }
    )
    dumped = part.model_dump(mode="json")["definition"]
    assert dumped["query"] == {"metric": "optimal_capacity"}
    assert dumped["marks"] == {"mean": True}
    # Top-level fields stay filled.
    assert dumped["form"] == "duration_curve"
    assert dumped["networks"] == ["n1"]
    assert AgentMessageParts(parts=[part]).model_dump(mode="json")["parts"][0][
        "definition"
    ]["query"] == {"metric": "optimal_capacity"}


def test_chart_part_from_create_chart_result_keeps_the_directive_query() -> None:
    """The production path: the tool's dump, `_build_part`, then the client's copy."""
    definition = parse_definition(
        {
            "source": "statistics",
            "form": "duration_curve",
            "query": {"metric": "optimal_capacity"},
            "networks": ["n1"],
            "marks": {"mean": True},
        }
    )
    result = {
        "definition": definition_payload(definition),
        "title": "Capacity",
        "project_id": UUID(int=1),
    }
    built = _build_part(ChartPart, result)
    assert built is not None
    dumped = built.part.model_dump(mode="json")["definition"]
    [leaf] = parse_leaf_lines(chart_directive(definition), "chart")
    assert dumped["query"] == json.loads(leaf.attrs["query"])
    assert dumped["marks"] == json.loads(leaf.attrs["marks"])
    assert dumped["query"] == {"metric": "optimal_capacity"}
    # A stored part reloads and dumps the same: the set-only form survives replay.
    stored = ChartPart.model_validate(built.part.model_dump(mode="json"))
    assert stored.model_dump(mode="json") == built.part.model_dump(mode="json")


def test_chart_part_schema_keeps_its_fields() -> None:
    """The serializer's return annotation must not flatten the schema to an object."""
    schema = ChartPart.model_json_schema(mode="serialization")
    assert {"type", "project_id", "definition", "title"} <= set(schema["properties"])
    assert "definition" in schema["required"]


def test_chart_part_dump_raises_no_serialization_warning() -> None:
    part = _chart_part(
        {
            "source": "statistics",
            "form": "duration_curve",
            "query": {"metric": "optimal_capacity"},
            "networks": ["n1"],
        }
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        part.model_dump(mode="json")
        part.model_dump()
