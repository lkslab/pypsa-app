"""Agent message part validation."""

import pytest
from pydantic import ValidationError

from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    AgentMessageResponse,
    AgentSessionUpdate,
)
from pypsa_app.backend.schemas.turn import (
    ModelConfig,
    ProjectDirInfo,
    SummaryEntry,
    role_config,
)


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


def test_agent_session_update_distinguishes_omitted_from_null_instructions() -> None:
    omitted = AgentSessionUpdate.model_validate({})
    assert "instructions" not in omitted.model_fields_set

    cleared = AgentSessionUpdate.model_validate({"instructions": None})
    assert "instructions" in cleared.model_fields_set
    assert cleared.instructions is None

    set_value = AgentSessionUpdate.model_validate({"instructions": "be terse"})
    assert "instructions" in set_value.model_fields_set
    assert set_value.instructions == "be terse"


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
                "directive": '::chart{source="statistics" networks=\'["n1"]\'}',
            }
        ],
    }
    part = AgentMessageParts.model_validate(raw).parts[0]
    assert part.type == "chart"
    assert part.definition.source == "statistics"
    assert part.title == "Capacity"


def test_task_ref_part_roundtrip() -> None:
    raw = {
        "version": 1,
        "parts": [
            {
                "type": "task-ref",
                "task_id": "8a3a2e6e-0000-0000-0000-000000000000",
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
    assert part.type == "task-ref"
    assert str(part.task_id) == "8a3a2e6e-0000-0000-0000-000000000000"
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
            "created_at": "2026-01-01T00:00:00",
        }
    )
    assert response.cache_read_tokens is None
    assert response.cache_write_tokens is None
    dumped = response.model_dump(mode="json")
    assert dumped["cache_read_tokens"] is None
    assert dumped["cache_write_tokens"] is None


def test_role_config_falls_back_to_chat() -> None:
    chat = ModelConfig(model="c", base_url="http://c")
    title = ModelConfig(model="t", base_url="http://t")
    roles = {"chat": chat, "title": title}
    assert role_config(roles, "title") is title
    assert role_config(roles, "subagent:x") is chat


def test_a_summary_entry_rejects_extras() -> None:
    with pytest.raises(ValidationError):
        SummaryEntry.model_validate({"content": "x", "extra": 1})
