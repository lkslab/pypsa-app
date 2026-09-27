"""AgentSettings: defaults and the exec-runtime literal.

Every VM host knob (image, sizing, caches) lives on `runner.settings.VmSettings`
now, exercised in `tests/runner/test_settings.py`; the microvm-requires-X
checks moved to `MicroVMRuntime.start()` (`tests/test_agent_sandbox_runtime.py`).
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


def test_admission_trio_defaults() -> None:
    settings = AgentSettings()
    assert settings.sandbox_max_vms == 4
    assert settings.sandbox_max_vms_per_user == 2
    assert settings.sandbox_admission_wait == 30.0


@pytest.mark.parametrize("field", ["sandbox_max_vms", "sandbox_max_vms_per_user"])
def test_admission_caps_below_one_fail(field: str) -> None:
    with pytest.raises(ValidationError):
        AgentSettings(**{field: 0})


def test_admission_wait_below_zero_fails() -> None:
    with pytest.raises(ValidationError):
        AgentSettings(sandbox_admission_wait=-1)


def test_env_prefix_is_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "unsafe-process")
    assert AgentSettings().exec_runtime == "unsafe-process"
