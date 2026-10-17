"""AgentSettings: defaults and the exec-runtime literal.

VM host knobs belong to the exec host (`tests/runner/test_settings.py`).
"""

import pytest
from pydantic import ValidationError

from agent.settings import AgentSettings


def test_defaults_to_disabled() -> None:
    settings = AgentSettings()
    assert settings.exec_runtime == "disabled"


def test_unknown_runtime_rejected() -> None:
    with pytest.raises(ValidationError):
        AgentSettings(exec_runtime="gvisor")


def test_microvm_is_not_a_valid_runtime() -> None:
    with pytest.raises(ValidationError):
        AgentSettings(exec_runtime="microvm")


def test_env_prefix_is_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "unsafe-process")
    assert AgentSettings().exec_runtime == "unsafe-process"
