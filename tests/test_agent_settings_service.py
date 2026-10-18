"""AgentSettings: defaults and the exec-runtime literal.

VM host knobs belong to the exec host (`tests/runner/test_settings.py`).
"""

import pytest
from pydantic import ValidationError

from pypsa_app.backend.agent.settings import AgentSettings


def test_defaults_to_disabled() -> None:
    settings = AgentSettings()
    assert settings.exec_runtime == "disabled"


def test_unknown_runtime_rejected() -> None:
    with pytest.raises(ValidationError):
        AgentSettings(exec_runtime="gvisor")


def test_microvm_is_not_a_valid_runtime() -> None:
    with pytest.raises(ValidationError):
        AgentSettings(exec_runtime="microvm")


def test_exec_host_url_without_secret_fails_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_EXEC_HOST_URL", "http://exec-host:1")
    monkeypatch.delenv("AGENT_EXEC_HOST_SECRET", raising=False)
    with pytest.raises(ValidationError, match="must be set together"):
        AgentSettings()


def test_exec_host_secret_without_url_fails_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGENT_EXEC_HOST_URL", raising=False)
    monkeypatch.setenv("AGENT_EXEC_HOST_SECRET", "s" * 16)
    with pytest.raises(ValidationError, match="must be set together"):
        AgentSettings()


def test_env_prefix_is_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "unsafe-process")
    assert AgentSettings().exec_runtime == "unsafe-process"
