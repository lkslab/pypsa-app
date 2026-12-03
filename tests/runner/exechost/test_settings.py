"""`ExecHostSettings` required fields and the derived `RunnerConfig`."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from runner.exechost.settings import ExecHostSettings, VmSettings
from runner.pixi import PixiLayout

SECRET = "s3cret-s3cret-s3cret"


def test_missing_secret_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EXEC_HOST_SECRET", raising=False)

    with pytest.raises(ValidationError):
        ExecHostSettings(projects_root="/work")  # type: ignore[call-arg]


def test_short_secret_is_refused() -> None:
    with pytest.raises(ValidationError):
        ExecHostSettings(
            secret="short", projects_root="/work", EXEC_RUNTIME="unsafe-process"
        )


def test_relative_projects_root_is_refused() -> None:
    with pytest.raises(ValidationError, match="absolute"):
        ExecHostSettings(
            secret=SECRET, projects_root="work", EXEC_RUNTIME="unsafe-process"
        )


def test_runtime_reads_exec_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXEC_RUNTIME", "unsafe-process")
    monkeypatch.setenv("EXEC_HOST_SECRET", SECRET)
    monkeypatch.setenv("EXEC_HOST_PROJECTS_ROOT", "/work")

    assert ExecHostSettings().runtime == "unsafe-process"  # type: ignore[call-arg]


def test_runtime_defaults_to_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EXEC_RUNTIME", raising=False)

    assert ExecHostSettings(secret=SECRET, projects_root="/work").runtime == "disabled"


def test_runtime_refuses_unknown_values() -> None:
    with pytest.raises(ValidationError, match="EXEC_RUNTIME"):
        ExecHostSettings(
            secret=SECRET,
            projects_root="/work",
            EXEC_RUNTIME="exec-host",  # type: ignore[arg-type]
        )


def test_runner_config_falls_back_to_the_legacy_cache_without_a_store() -> None:
    settings = ExecHostSettings(
        secret=SECRET, projects_root="/work", EXEC_RUNTIME="unsafe-process"
    )

    config = settings.runner_config(VmSettings(store_dir=None))

    assert config.site_tier == "/work/.snakemake-cache"
    assert settings.legacy_cache_dir == "/work/.snakemake-cache"
    assert config.local_runtime == "unsafe-process"
    assert not hasattr(config, "vm")
    assert not hasattr(config, "max_vms")
    assert config.default_snakemake_args == ["--cores", "all", "--keep-going"]


def test_runner_config_site_tier_is_the_vm_store_tier() -> None:
    settings = ExecHostSettings(
        secret=SECRET, projects_root="/work", EXEC_RUNTIME="unsafe-process"
    )

    config = settings.runner_config(VmSettings(store_dir="/store"))

    assert config.site_tier == "/store/tier"


def test_runner_config_carries_the_vm_install_timeout() -> None:
    settings = ExecHostSettings(
        secret=SECRET, projects_root="/work", EXEC_RUNTIME="unsafe-process"
    )

    config = settings.runner_config(VmSettings(install_timeout=900))

    assert config.install_timeout == 900


def test_runner_config_derives_the_pixi_layout_beneath_the_projects_root() -> None:
    settings = ExecHostSettings(
        secret=SECRET, projects_root="/work", EXEC_RUNTIME="unsafe-process"
    )

    config = settings.runner_config(VmSettings())

    assert config.pixi == PixiLayout.from_root("/work/.pixi")


def test_runner_config_prefers_the_vm_pixi_layout() -> None:
    settings = ExecHostSettings(
        secret=SECRET, projects_root="/work", EXEC_RUNTIME="unsafe-process"
    )

    config = settings.runner_config(VmSettings(pixi_dir="/pixi"))

    assert config.pixi == PixiLayout.from_root("/pixi")
