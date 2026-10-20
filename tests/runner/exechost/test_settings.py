"""`ExecHostSettings` required fields and the derived `RunnerConfig`."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from runner.exechost.settings import ExecHostSettings
from runner.pixi import PixiLayout
from runner.settings import VmSettings

SECRET = "s3cret-s3cret-s3cret"


def test_missing_secret_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EXEC_HOST_SECRET", raising=False)

    with pytest.raises(ValidationError):
        ExecHostSettings(projects_root="/work")  # type: ignore[call-arg]


def test_short_secret_is_refused() -> None:
    with pytest.raises(ValidationError):
        ExecHostSettings(secret="short", projects_root="/work")


def test_relative_projects_root_is_refused() -> None:
    with pytest.raises(ValidationError, match="absolute"):
        ExecHostSettings(secret=SECRET, projects_root="work")


def test_runtime_reads_exec_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXEC_RUNTIME", "unsafe-process")
    monkeypatch.setenv("EXEC_HOST_SECRET", SECRET)
    monkeypatch.setenv("EXEC_HOST_PROJECTS_ROOT", "/work")

    assert ExecHostSettings().runtime == "unsafe-process"  # type: ignore[call-arg]


def test_runtime_defaults_to_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EXEC_RUNTIME", raising=False)

    assert ExecHostSettings(secret=SECRET, projects_root="/work").runtime == "disabled"


def test_runner_config_derives_cache_dir_from_projects_root() -> None:
    settings = ExecHostSettings(
        secret=SECRET, projects_root="/work", EXEC_RUNTIME="unsafe-process"
    )

    config = settings.runner_config(VmSettings(cache_dir=None))

    assert config.cache_dir == "/work/.snakemake-cache"
    assert config.local_runtime == "unsafe-process"
    assert config.max_vms == 4
    assert config.vm is None
    assert config.default_snakemake_args == ["--cores", "all", "--keep-going"]


def test_runner_config_prefers_the_vm_cache_dir() -> None:
    settings = ExecHostSettings(secret=SECRET, projects_root="/work")

    config = settings.runner_config(VmSettings(cache_dir="/cache"))

    assert config.cache_dir == "/cache"


def test_runner_config_carries_vm_only_under_microvm() -> None:
    settings = ExecHostSettings(
        secret=SECRET, projects_root="/work", EXEC_RUNTIME="microvm"
    )
    vm = VmSettings(image="img", pixi_dir="/pixi")

    assert settings.runner_config(vm).vm == vm


def test_runner_config_derives_the_pixi_layout_beneath_the_projects_root() -> None:
    settings = ExecHostSettings(secret=SECRET, projects_root="/work")

    config = settings.runner_config(VmSettings())

    assert config.pixi == PixiLayout.from_root("/work/.pixi")


def test_runner_config_prefers_the_vm_pixi_layout() -> None:
    settings = ExecHostSettings(secret=SECRET, projects_root="/work")

    config = settings.runner_config(VmSettings(pixi_dir="/pixi"))

    assert config.pixi == PixiLayout.from_root("/pixi")
