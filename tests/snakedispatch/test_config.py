from __future__ import annotations

import pytest
from pydantic import ValidationError

from snakedispatch.config import LauncherConfig


class TestLocalRuntime:
    def test_defaults_to_disabled(self):
        config = LauncherConfig()

        assert config.local_runtime == "disabled"

    def test_unsafe_process_is_accepted(self):
        config = LauncherConfig(local_runtime="unsafe-process")

        assert config.local_runtime == "unsafe-process"

    def test_microvm_requires_image_and_pixi_cache_dir(self):
        with pytest.raises(ValidationError):
            LauncherConfig(local_runtime="microvm")

    def test_microvm_is_accepted_with_image_and_pixi_cache_dir(self):
        config = LauncherConfig(
            local_runtime="microvm",
            image="ghcr.io/example/runner:latest",
            pixi_cache_dir="/data/pixi-cache",
        )

        assert config.local_runtime == "microvm"

    def test_gvisor_is_rejected_as_an_unknown_literal(self):
        with pytest.raises(ValidationError):
            LauncherConfig(local_runtime="gvisor")

    def test_slurm_is_rejected_as_a_local_runtime(self):
        with pytest.raises(ValidationError):
            LauncherConfig(local_runtime="slurm")


class TestCacheDir:
    def test_unset_stays_none(self):
        config = LauncherConfig()

        assert config.cache_dir is None

    def test_relative_value_fails_validation(self):
        with pytest.raises(ValidationError):
            LauncherConfig(cache_dir="relative/cache")

    def test_absolute_value_is_accepted(self):
        config = LauncherConfig(cache_dir="/data/cache")

        assert config.cache_dir == "/data/cache"


class TestMicrovmRuntimeRequirements:
    def test_microvm_alone_fails_naming_image(self):
        with pytest.raises(ValidationError, match="image is required"):
            LauncherConfig(local_runtime="microvm")

    def test_microvm_with_image_but_no_pixi_cache_dir_fails(self):
        with pytest.raises(ValidationError, match="pixi_cache_dir is required"):
            LauncherConfig(
                local_runtime="microvm", image="ghcr.io/example/runner:latest"
            )

    def test_microvm_with_image_and_pixi_cache_dir_passes(self):
        config = LauncherConfig(
            local_runtime="microvm",
            image="ghcr.io/example/runner:latest",
            pixi_cache_dir="/data/pixi-cache",
        )

        assert config.image == "ghcr.io/example/runner:latest"
        assert config.pixi_cache_dir == "/data/pixi-cache"

    def test_relative_pixi_cache_dir_fails(self):
        with pytest.raises(ValidationError, match="pixi_cache_dir must be"):
            LauncherConfig(
                local_runtime="microvm",
                image="ghcr.io/example/runner:latest",
                pixi_cache_dir="relative/pixi-cache",
            )

    def test_relative_download_cache_dir_fails(self):
        with pytest.raises(ValidationError, match="download_cache_dir must be"):
            LauncherConfig(download_cache_dir="relative/download-cache")

    def test_vm_memory_mib_below_floor_fails(self):
        with pytest.raises(ValidationError):
            LauncherConfig(vm_memory_mib=512)

    def test_vm_cpus_below_one_fails(self):
        with pytest.raises(ValidationError):
            LauncherConfig(vm_cpus=0)

    def test_max_vms_below_one_fails(self):
        with pytest.raises(ValidationError):
            LauncherConfig(max_vms=0)

    def test_vm_field_defaults(self):
        config = LauncherConfig()

        assert config.image is None
        assert config.vm_cpus is None
        assert config.vm_memory_mib is None
        assert config.vm_rootfs_mib == 8192
        assert config.workdir_quota_mib == 204800
        assert config.cache_quota_mib == 512000
        assert config.max_vms == 1
        assert config.pixi_cache_dir is None
        assert config.download_cache_dir is None


class TestResolvedVmCpus:
    def test_explicit_value_wins(self, monkeypatch):
        monkeypatch.setattr("snakedispatch.config.host_cpu_count", lambda: 16)
        config = LauncherConfig(vm_cpus=2)

        assert config.resolved_vm_cpus == 2

    def test_falls_back_to_host_minus_one(self, monkeypatch):
        monkeypatch.setattr("snakedispatch.config.host_cpu_count", lambda: 16)
        config = LauncherConfig()

        assert config.resolved_vm_cpus == 15

    def test_never_goes_below_one_on_a_single_core_host(self, monkeypatch):
        monkeypatch.setattr("snakedispatch.config.host_cpu_count", lambda: 1)
        config = LauncherConfig()

        assert config.resolved_vm_cpus == 1


class TestResolvedVmMemoryMib:
    def test_explicit_value_wins(self, monkeypatch):
        monkeypatch.setattr("snakedispatch.config.host_memory_mib", lambda: 65536)
        config = LauncherConfig(vm_memory_mib=4096)

        assert config.resolved_vm_memory_mib == 4096

    def test_falls_back_to_host_minus_headroom(self, monkeypatch):
        monkeypatch.setattr("snakedispatch.config.host_memory_mib", lambda: 65536)
        config = LauncherConfig(max_vms=2)

        assert config.resolved_vm_memory_mib == 65536 - 3072
