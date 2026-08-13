"""Agent message part validation."""

import pytest
from pydantic import ValidationError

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
