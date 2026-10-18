"""`VmSettings`: env prefix, absolute-path validation, and the host-derived
run-VM sizing defaults."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from runner.pixi import PixiLayout
from runner.settings import VmSettings

if TYPE_CHECKING:
    from pathlib import Path


class TestEnvPrefix:
    def test_defaults_are_all_unset_or_stock(self) -> None:
        vm = VmSettings()

        assert vm.image is None
        assert vm.pixi_dir is None
        assert vm.pixi_cache_dir is None
        assert vm.pixi_layout is None
        assert vm.install_cpus == 2
        assert vm.install_memory_mib == 4096
        assert vm.install_rootfs_mib == 2048
        assert vm.install_timeout == 1800
        assert vm.download_cache_dir is None
        assert vm.cache_dir is None
        assert vm.cache_quota_mib == 512000
        assert vm.workdir_quota_mib == 204800
        assert vm.tool_cpus == 2
        assert vm.tool_memory_mib == 4096
        assert vm.tool_rootfs_mib == 2048
        assert vm.dryrun_cpus == 2
        assert vm.dryrun_memory_mib == 4096
        assert vm.dryrun_rootfs_mib == 2048
        assert vm.run_cpus is None
        assert vm.run_memory_mib is None
        assert vm.run_rootfs_mib == 8192
        assert vm.run_env == {}

    def test_env_prefix_is_vm(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VM_IMAGE", "ghcr.io/example/runner:latest")

        vm = VmSettings()

        assert vm.image == "ghcr.io/example/runner:latest"

    def test_env_is_case_insensitive(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("vm_pixi_cache_dir", "/data/pixi-cache")

        assert VmSettings().pixi_cache_dir == "/data/pixi-cache"


class TestEnvFile:
    def test_env_file_value_is_read(self, tmp_path: Path) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text("VM_IMAGE=ghcr.io/example/from-env-file:latest\n")

        vm = VmSettings(_env_file=env_file)  # type: ignore[call-arg]

        assert vm.image == "ghcr.io/example/from-env-file:latest"


class TestAbsolutePathValidation:
    @pytest.mark.parametrize(
        "field", ["cache_dir", "pixi_dir", "pixi_cache_dir", "download_cache_dir"]
    )
    def test_relative_value_fails_naming_the_env_var(self, field: str) -> None:
        with pytest.raises(ValidationError, match=f"VM_{field.upper()} must be"):
            VmSettings(**{field: "relative/path"})

    @pytest.mark.parametrize(
        "field", ["cache_dir", "pixi_dir", "pixi_cache_dir", "download_cache_dir"]
    )
    def test_absolute_value_is_accepted(self, field: str) -> None:
        vm = VmSettings(**{field: f"/data/{field}"})

        assert getattr(vm, field) == f"/data/{field}"


class TestCapsBelowFloorFail:
    @pytest.mark.parametrize(
        "field",
        [
            "cache_quota_mib",
            "workdir_quota_mib",
            "tool_cpus",
            "tool_memory_mib",
            "tool_rootfs_mib",
            "dryrun_cpus",
            "dryrun_memory_mib",
            "dryrun_rootfs_mib",
            "run_cpus",
        ],
    )
    def test_zero_fails(self, field: str) -> None:
        with pytest.raises(ValidationError):
            VmSettings(**{field: 0})

    def test_run_memory_mib_below_1024_fails(self) -> None:
        with pytest.raises(ValidationError):
            VmSettings(run_memory_mib=512)


class TestResolvedRunCpus:
    def test_explicit_value_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("runner.settings.host_cpu_count", lambda: 16)
        vm = VmSettings(run_cpus=2)

        assert vm.resolved_run_cpus == 2

    def test_falls_back_to_host_minus_one(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("runner.settings.host_cpu_count", lambda: 16)
        vm = VmSettings()

        assert vm.resolved_run_cpus == 15

    def test_never_goes_below_one_on_a_single_core_host(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("runner.settings.host_cpu_count", lambda: 1)
        vm = VmSettings()

        assert vm.resolved_run_cpus == 1


class TestResolvedRunMemoryMib:
    def test_explicit_value_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("runner.settings.host_memory_mib", lambda: 65536)
        vm = VmSettings(run_memory_mib=4096)

        assert vm.resolved_run_memory_mib(max_vms=1) == 4096

    def test_falls_back_to_host_minus_headroom(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("runner.settings.host_memory_mib", lambda: 65536)
        vm = VmSettings()

        assert vm.resolved_run_memory_mib(max_vms=2) == 65536 - 3072


class TestPixiLayout:
    def test_pixi_dir_derives_cache_and_envs(self) -> None:
        layout = VmSettings(pixi_dir="/p").pixi_layout

        assert layout == PixiLayout(root="/p", cache_dir="/p/cache", envs_dir="/p/envs")

    def test_legacy_cache_dir_nests_envs_inside_it_and_warns(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING):
            layout = VmSettings(pixi_cache_dir="/d/pixi-cache").pixi_layout

        assert layout == PixiLayout(
            root="/d/pixi-cache",
            cache_dir="/d/pixi-cache",
            envs_dir="/d/pixi-cache/envs",
        )
        assert [
            r.getMessage()
            for r in caplog.records
            if "VM_PIXI_CACHE_DIR" in r.getMessage()
        ]

    def test_pixi_dir_wins_over_the_legacy_cache_dir_without_a_warning(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING):
            layout = VmSettings(pixi_dir="/p", pixi_cache_dir="/d/c").pixi_layout

        assert layout is not None
        assert layout.cache_dir == "/p/cache"
        assert not caplog.records

    def test_install_timeout_below_a_minute_fails(self) -> None:
        with pytest.raises(ValidationError, match="install_timeout"):
            VmSettings(install_timeout=59)
