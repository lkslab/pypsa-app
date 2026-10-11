"""Agent message part validation."""

import pytest
from pydantic import ValidationError

from agent_contract.schemas import (
    ExecConfig,
    KnowledgeConfig,
    ModelConfig,
    ProjectDirInfo,
    TurnRequest,
    role_config,
)
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    AgentMessageResponse,
    AgentSessionUpdate,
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


def _base_turn_request() -> dict:
    return {
        "session_id": "s1",
        "message_id": "m1",
        "user_id": "u1",
        "prompt": "hi",
        "history": [{"kind": "text", "role": "user", "content": "earlier"}],
        "roles": {"chat": {"model": "claude", "base_url": "http://llm"}},
        "app": {"base_url": "http://x", "turn_token": "t"},
    }


def test_turn_request_requires_user_id() -> None:
    raw = _base_turn_request()
    del raw["user_id"]
    with pytest.raises(ValidationError):
        TurnRequest.model_validate(raw)


def test_turn_request_requires_prompt() -> None:
    raw = _base_turn_request()
    del raw["prompt"]
    with pytest.raises(ValidationError):
        TurnRequest.model_validate(raw)


def test_turn_request_rejects_an_unknown_top_level_field() -> None:
    raw = _base_turn_request()
    raw["bogus_field"] = "nope"
    with pytest.raises(ValidationError):
        TurnRequest.model_validate(raw)


def test_turn_request_nested_blocks_reject_extras() -> None:
    raw = _base_turn_request()
    raw["roles"] = {"chat": {**raw["roles"]["chat"], "bogus_field": "nope"}}
    with pytest.raises(ValidationError):
        TurnRequest.model_validate(raw)


def test_turn_request_project_block_rejects_extras() -> None:
    raw = _base_turn_request()
    raw["project"] = {
        "project_id": "p1",
        "workdir": "/data/projects/p1",
        "bogus_field": "nope",
    }
    with pytest.raises(ValidationError):
        TurnRequest.model_validate(raw)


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


def test_turn_request_parses_without_exec_and_project() -> None:
    parsed = TurnRequest.model_validate(_base_turn_request())
    assert parsed.exec is None
    assert parsed.project is None
    assert parsed.knowledge is None


def test_turn_request_parses_with_knowledge() -> None:
    raw = _base_turn_request()
    raw["knowledge"] = {"root": "/data/knowledge", "model": "pypsa-eur"}
    parsed = TurnRequest.model_validate(raw)
    assert parsed.knowledge == KnowledgeConfig(
        root="/data/knowledge", model="pypsa-eur"
    )


def test_turn_request_history_discriminates_text_and_recorded_entries() -> None:
    raw = _base_turn_request()
    raw["history"] = [
        {"kind": "text", "role": "user", "content": "earlier"},
        {"kind": "recorded", "messages": [{"kind": "request", "parts": []}]},
    ]
    parsed = TurnRequest.model_validate(raw)
    assert parsed.history[0].kind == "text"
    assert parsed.history[1].kind == "recorded"
    assert parsed.history[1].messages == [{"kind": "request", "parts": []}]


def test_turn_request_roundtrips_exec_and_project() -> None:
    raw = _base_turn_request()
    raw["exec"] = {
        "python": "/usr/bin/python3",
        "timeout": 120,
        "output_cap": 32768,
        "default_repo_url": "https://github.com/PyPSA/pypsa-eur",
        "dryrun_timeout": 300,
        "report_run_timeout": 600,
    }
    raw["project"] = {
        "project_id": "p1",
        "workflow_url": "https://github.com/PyPSA/pypsa-eur",
        "workdir": "/data/projects/p1",
    }
    parsed = TurnRequest.model_validate(raw)
    assert parsed.exec == ExecConfig(**raw["exec"])
    assert parsed.project == ProjectDirInfo(**raw["project"])
    assert TurnRequest.model_validate(parsed.model_dump()) == parsed


def test_agent_session_update_distinguishes_omitted_from_null_instructions() -> None:
    omitted = AgentSessionUpdate.model_validate({})
    assert "instructions" not in omitted.model_fields_set

    cleared = AgentSessionUpdate.model_validate({"instructions": None})
    assert "instructions" in cleared.model_fields_set
    assert cleared.instructions is None

    set_value = AgentSessionUpdate.model_validate({"instructions": "be terse"})
    assert "instructions" in set_value.model_fields_set
    assert set_value.instructions == "be terse"


def test_plot_part_roundtrip() -> None:
    raw = {
        "version": 1,
        "parts": [
            {
                "type": "plot",
                "kind": "capacity_mix",
                "network_id": "8a3a2e6e-0000-0000-0000-000000000000",
                "params": {"step": "2030"},
                "directive": '::plot{kind="capacity_mix" network=8a3a2e6e}',
            }
        ],
    }
    parsed = AgentMessageParts.model_validate(raw)
    part = parsed.parts[0]
    assert part.type == "plot"
    assert part.kind == "capacity_mix"
    assert str(part.network_id) == "8a3a2e6e-0000-0000-0000-000000000000"
    assert part.params == {"step": "2030"}


def test_custom_figure_part_roundtrip() -> None:
    raw = {
        "version": 1,
        "parts": [
            {
                "type": "custom-figure",
                "figure_id": "deadbeef" * 4,
                "project_id": "8a3a2e6e-0000-0000-0000-000000000001",
                "title": "Capacity mix",
                "directive": f'::figure{{id="{"deadbeef" * 4}"}}',
            }
        ],
    }
    parsed = AgentMessageParts.model_validate(raw)
    part = parsed.parts[0]
    assert part.type == "custom-figure"
    assert part.figure_id == "deadbeef" * 4
    assert str(part.project_id) == "8a3a2e6e-0000-0000-0000-000000000001"
    assert part.title == "Capacity mix"


def test_chart_part_roundtrip() -> None:
    chart_id = "33333333-4444-5555-6666-777777777777"
    raw = {
        "version": 1,
        "parts": [
            {
                "type": "chart",
                "chart_id": chart_id,
                "project_id": "8a3a2e6e-0000-0000-0000-000000000001",
                "title": "Capacity",
                "directive": f'::chart{{id="{chart_id.replace("-", "")}"}}',
            }
        ],
    }
    part = AgentMessageParts.model_validate(raw).parts[0]
    assert part.type == "chart"
    assert part.chart_id == chart_id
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


def _roles_request(roles: dict) -> dict:
    return {**_base_turn_request(), "roles": roles}


CHAT = {"model": "claude", "base_url": "http://llm"}


def test_turn_request_requires_a_chat_role() -> None:
    with pytest.raises(ValidationError, match="chat"):
        TurnRequest.model_validate(_roles_request({"title": CHAT}))


def test_turn_request_rejects_a_decision_kind_on_the_chat_role() -> None:
    with pytest.raises(ValidationError, match="chat"):
        TurnRequest.model_validate(
            _roles_request({"chat": {**CHAT, "kind": "decision"}})
        )


def test_turn_request_rejects_a_decision_kind_on_a_subagent_role() -> None:
    with pytest.raises(ValidationError, match="decision"):
        TurnRequest.model_validate(
            _roles_request(
                {"chat": CHAT, "subagent:helper": {**CHAT, "kind": "decision"}}
            )
        )


def test_turn_request_accepts_a_decision_kind_on_the_decision_role() -> None:
    parsed = TurnRequest.model_validate(
        _roles_request({"chat": CHAT, "decision": {**CHAT, "kind": "decision"}})
    )
    assert parsed.roles["decision"].kind == "decision"
    assert parsed.roles["chat"].kind == "chat"


def test_role_config_falls_back_to_chat() -> None:
    chat = ModelConfig(model="c", base_url="http://c")
    title = ModelConfig(model="t", base_url="http://t")
    roles = {"chat": chat, "title": title}
    assert role_config(roles, "title") is title
    assert role_config(roles, "subagent:x") is chat
