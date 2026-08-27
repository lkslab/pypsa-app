"""Agent message part validation."""

import pytest
from pydantic import ValidationError

from agent.schemas import ExecConfig, ProjectDirInfo, TurnRequest
from pypsa_app.backend.schemas.agent import AgentMessageParts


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
            {
                "type": "report-ref",
                "report_id": "8a3a2e6e-0000-0000-0000-000000000000",
                "name": "My report",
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
        "messages": [{"role": "user", "content": "hi"}],
        "model": {"model": "claude", "base_url": "http://llm"},
        "app": {"base_url": "http://x", "turn_token": "t"},
    }


def test_turn_request_parses_without_exec_and_project() -> None:
    parsed = TurnRequest.model_validate(_base_turn_request())
    assert parsed.exec is None
    assert parsed.project is None


def test_turn_request_roundtrips_exec_and_project() -> None:
    raw = _base_turn_request()
    raw["exec"] = {
        "projects_root": "/data/projects",
        "python": "/usr/bin/python3",
        "timeout": 120,
        "output_cap": 32768,
        "default_repo_url": "https://github.com/PyPSA/pypsa-eur",
    }
    raw["project"] = {
        "project_id": "p1",
        "workflow_url": "https://github.com/PyPSA/pypsa-eur",
    }
    parsed = TurnRequest.model_validate(raw)
    assert parsed.exec == ExecConfig(**raw["exec"])
    assert parsed.project == ProjectDirInfo(**raw["project"])
    assert TurnRequest.model_validate(parsed.model_dump()) == parsed
