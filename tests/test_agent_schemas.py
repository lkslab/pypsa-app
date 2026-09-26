"""Agent message part validation."""

import pytest
from pydantic import ValidationError

from agent.schemas import (
    ArmedMonitor,
    ExecConfig,
    KnowledgeConfig,
    ModelConfig,
    MonitorContext,
    ProjectDirInfo,
    SubagentBlock,
    TurnRequest,
)
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    AgentMessageResponse,
    AgentSessionResponse,
    AgentSessionUpdate,
    MonitorResponse,
    SubagentDispatchRequest,
    SubagentDispatchResponse,
)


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


def test_monitor_context_validates_with_an_armed_subagent_kind_monitor() -> None:
    """An armed subagent-kind monitor must validate: a parent turn opened (or
    resumed) while a child dispatch is still in flight serialises one of
    these into the turn payload."""
    monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="subagent",
                subject_id="msg-1",
                name="researcher",
                started_at="2026-01-01T00:00:00",
                deadline="2026-01-01T00:30:00",
            )
        ]
    )
    assert monitors.armed[0].kind == "subagent"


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
        "model": {"model": "claude", "base_url": "http://llm"},
        "app": {"base_url": "http://x", "turn_token": "t"},
    }


def test_turn_request_requires_user_id() -> None:
    raw = _base_turn_request()
    del raw["user_id"]
    with pytest.raises(ValidationError):
        TurnRequest.model_validate(raw)


def test_turn_request_rejects_an_unknown_top_level_field() -> None:
    raw = _base_turn_request()
    raw["bogus_field"] = "nope"
    with pytest.raises(ValidationError):
        TurnRequest.model_validate(raw)


def test_turn_request_nested_blocks_reject_extras() -> None:
    raw = _base_turn_request()
    raw["model"] = {**raw["model"], "bogus_field": "nope"}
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


def test_turn_request_subagent_block_rejects_extras() -> None:
    raw = _base_turn_request()
    raw["subagent"] = {"name": "researcher", "input": {}, "bogus_field": "nope"}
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


def test_subagent_block_rejects_extras() -> None:
    with pytest.raises(ValidationError):
        SubagentBlock.model_validate(
            {"name": "researcher", "input": {}, "bogus_field": "nope"}
        )


def test_turn_request_parses_without_exec_and_project() -> None:
    parsed = TurnRequest.model_validate(_base_turn_request())
    assert parsed.exec is None
    assert parsed.project is None
    assert parsed.knowledge is None


def test_turn_request_parses_with_knowledge() -> None:
    raw = _base_turn_request()
    raw["knowledge"] = {"root": "/data/knowledge"}
    parsed = TurnRequest.model_validate(raw)
    assert parsed.knowledge == KnowledgeConfig(root="/data/knowledge")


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


def test_subagent_input_part_roundtrip() -> None:
    raw = {
        "version": 1,
        "parts": [{"type": "subagent-input", "input": {"question": "why?"}}],
    }
    parsed = AgentMessageParts.model_validate(raw)
    part = parsed.parts[0]
    assert part.type == "subagent-input"
    assert part.input == {"question": "why?"}


def test_subagent_output_part_roundtrip() -> None:
    envelope = {
        "output": {"answer": "42"},
        "error": None,
        "requests": 2,
        "input_tokens": 10,
        "output_tokens": 5,
    }
    raw = {"version": 1, "parts": [{"type": "output", "envelope": envelope}]}
    parsed = AgentMessageParts.model_validate(raw)
    part = parsed.parts[0]
    assert part.type == "output"
    assert part.envelope == envelope


def test_subagent_ref_part_roundtrip() -> None:
    raw = {
        "version": 1,
        "parts": [
            {
                "type": "subagent-ref",
                "session_id": "8a3a2e6e-0000-0000-0000-000000000000",
                "name": "researcher",
                "status": "finished",
                "error": None,
                "envelope": {
                    "output": "done",
                    "error": None,
                    "requests": 1,
                    "input_tokens": 3,
                    "output_tokens": 4,
                },
                "started_at": "2026-01-01T00:00:00",
                "finished_at": "2026-01-01T00:05:00",
            }
        ],
    }
    parsed = AgentMessageParts.model_validate(raw)
    part = parsed.parts[0]
    assert part.type == "subagent-ref"
    assert part.name == "researcher"
    assert str(part.session_id) == "8a3a2e6e-0000-0000-0000-000000000000"
    assert part.status == "finished"


def test_subagent_ref_part_allows_null_session_id_and_envelope() -> None:
    """An expired watch never learns the child session's outcome, so its
    ref part carries no session id or envelope, just the collapsed status."""
    raw = {
        "version": 1,
        "parts": [
            {
                "type": "subagent-ref",
                "session_id": None,
                "name": "researcher",
                "status": "timed_out",
                "error": None,
                "envelope": None,
                "started_at": "2026-01-01T00:00:00",
                "finished_at": "2026-01-01T00:05:00",
            }
        ],
    }
    parsed = AgentMessageParts.model_validate(raw)
    part = parsed.parts[0]
    assert part.type == "subagent-ref"
    assert part.session_id is None
    assert part.envelope is None
    assert part.status == "timed_out"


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


def test_subagent_dispatch_request_requires_name_and_bounds_call_id() -> None:
    with pytest.raises(ValidationError):
        SubagentDispatchRequest.model_validate({"name": "", "input": {}})

    with pytest.raises(ValidationError):
        SubagentDispatchRequest.model_validate(
            {"name": "researcher", "input": {}, "call_id": "x" * 256}
        )

    parsed = SubagentDispatchRequest.model_validate(
        {"name": "researcher", "input": {"q": "1"}, "call_id": "call-1"}
    )
    assert parsed.name == "researcher"
    assert parsed.call_id == "call-1"


def test_subagent_dispatch_response_status_is_fixed() -> None:
    response = SubagentDispatchResponse.model_validate(
        {
            "monitor_id": "8a3a2e6e-0000-0000-0000-000000000000",
            "session_id": "8a3a2e6e-0000-0000-0000-000000000001",
            "name": "researcher",
            "status": "dispatched",
        }
    )
    assert response.status == "dispatched"

    with pytest.raises(ValidationError):
        SubagentDispatchResponse.model_validate(
            {
                "monitor_id": "8a3a2e6e-0000-0000-0000-000000000000",
                "session_id": "8a3a2e6e-0000-0000-0000-000000000001",
                "name": "researcher",
                "status": "bogus",
            }
        )


def test_monitor_response_accepts_subagent_kind_and_child_session_id() -> None:
    monitor = MonitorResponse.model_validate(
        {
            "id": "8a3a2e6e-0000-0000-0000-000000000000",
            "kind": "subagent",
            "subject_id": "8a3a2e6e-0000-0000-0000-000000000001",
            "name": "researcher",
            "state": "armed",
            "started_at": "2026-01-01T00:00:00",
            "child_session_id": "8a3a2e6e-0000-0000-0000-000000000002",
        }
    )
    assert monitor.kind == "subagent"
    assert str(monitor.child_session_id) == "8a3a2e6e-0000-0000-0000-000000000002"


def test_agent_session_response_carries_subagent_lineage_fields() -> None:
    response = AgentSessionResponse.model_validate(
        {
            "id": "8a3a2e6e-0000-0000-0000-000000000000",
            "name": "child",
            "model": None,
            "project_id": "8a3a2e6e-0000-0000-0000-000000000001",
            "subagent_name": "researcher",
            "parent_message_id": "8a3a2e6e-0000-0000-0000-000000000002",
            "parent_session_id": "8a3a2e6e-0000-0000-0000-000000000003",
            "created_at": "2026-01-01T00:00:00",
            "updated_at": "2026-01-01T00:00:00",
        }
    )
    assert response.subagent_name == "researcher"
    assert str(response.parent_session_id) == "8a3a2e6e-0000-0000-0000-000000000003"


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
