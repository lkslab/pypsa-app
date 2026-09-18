"""AgentSettings: defaults, runtime validation, and the microvm image guard."""

import pytest
from pydantic import ValidationError

from agent.settings import AgentSettings


def test_defaults_to_disabled() -> None:
    settings = AgentSettings()
    assert settings.exec_runtime == "disabled"
    assert settings.sandbox_image is None


def test_unknown_runtime_rejected() -> None:
    with pytest.raises(ValidationError):
        AgentSettings(exec_runtime="gvisor")


def test_microvm_without_image_fails_with_named_message() -> None:
    with pytest.raises(ValidationError, match="AGENT_SANDBOX_IMAGE is required"):
        AgentSettings(exec_runtime="microvm")


def test_microvm_with_image_succeeds() -> None:
    settings = AgentSettings(
        exec_runtime="microvm",
        sandbox_image="ghcr.io/x/y:1",
        runner_image="ghcr.io/x/runner:1",
        pixi_cache_dir="/cache/pixi",
    )
    assert settings.sandbox_image == "ghcr.io/x/y:1"


def test_microvm_without_runner_image_fails_with_named_message() -> None:
    with pytest.raises(ValidationError, match="AGENT_RUNNER_IMAGE is required"):
        AgentSettings(
            exec_runtime="microvm",
            sandbox_image="ghcr.io/x/y:1",
            pixi_cache_dir="/cache/pixi",
        )


def test_microvm_without_pixi_cache_dir_fails_with_named_message() -> None:
    with pytest.raises(ValidationError, match="AGENT_PIXI_CACHE_DIR is required"):
        AgentSettings(
            exec_runtime="microvm",
            sandbox_image="ghcr.io/x/y:1",
            runner_image="ghcr.io/x/runner:1",
        )


def test_disabled_needs_neither_runner_image_nor_pixi_cache_dir() -> None:
    settings = AgentSettings(exec_runtime="disabled")
    assert settings.runner_image is None
    assert settings.pixi_cache_dir is None


@pytest.mark.parametrize(
    "field", ["pixi_cache_dir", "download_cache_dir", "output_cache_dir"]
)
def test_cache_dirs_must_be_absolute(field: str) -> None:
    with pytest.raises(ValidationError, match="must be an absolute path"):
        AgentSettings(**{field: "relative/path"})


@pytest.mark.parametrize(
    "field",
    [
        "sandbox_cpus",
        "sandbox_memory_mib",
        "sandbox_rootfs_mib",
        "sandbox_workdir_quota_mib",
        "sandbox_max_vms",
        "sandbox_max_vms_per_user",
        "dryrun_cpus",
        "dryrun_memory_mib",
        "dryrun_rootfs_mib",
        "cache_quota_mib",
    ],
)
def test_caps_below_one_fail(field: str) -> None:
    with pytest.raises(ValidationError):
        AgentSettings(**{field: 0})


def test_env_prefix_is_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "unsafe-process")
    assert AgentSettings().exec_runtime == "unsafe-process"
