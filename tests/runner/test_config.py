from __future__ import annotations

import pytest
from pydantic import ValidationError

from runner.config import RunnerConfig
from runner.pixi import PixiLayout
from runner.settings import VmSettings


class TestLocalRuntime:
    def test_defaults_to_disabled(self):
        config = RunnerConfig()

        assert config.local_runtime == "disabled"

    def test_unsafe_process_is_accepted(self):
        config = RunnerConfig(local_runtime="unsafe-process")

        assert config.local_runtime == "unsafe-process"

    def test_microvm_requires_vm(self):
        with pytest.raises(ValidationError):
            RunnerConfig(local_runtime="microvm")

    def test_microvm_is_accepted_with_vm_image_and_pixi(self):
        config = RunnerConfig(
            local_runtime="microvm",
            vm=VmSettings(
                image="ghcr.io/example/runner:latest",
            ),
            pixi=PixiLayout.from_root("/data/pixi"),
        )

        assert config.local_runtime == "microvm"

    def test_gvisor_is_rejected_as_an_unknown_literal(self):
        with pytest.raises(ValidationError):
            RunnerConfig(local_runtime="gvisor")

    def test_slurm_validates_as_a_local_runtime(self):
        assert RunnerConfig(local_runtime="slurm").local_runtime == "slurm"


class TestCacheDir:
    def test_unset_stays_none(self):
        config = RunnerConfig()

        assert config.cache_dir is None

    def test_relative_value_fails_validation(self):
        with pytest.raises(ValidationError):
            RunnerConfig(cache_dir="relative/cache")

    def test_tilde_rooted_value_is_accepted_for_slurm(self):
        config = RunnerConfig(local_runtime="slurm", cache_dir="~/x")

        assert config.cache_dir == "~/x"

    @pytest.mark.parametrize("runtime", ["unsafe-process", "disabled"])
    def test_tilde_rooted_value_fails_for_other_runtimes(self, runtime):
        with pytest.raises(ValidationError):
            RunnerConfig(local_runtime=runtime, cache_dir="~/x")

    def test_bare_name_fails_validation(self):
        with pytest.raises(ValidationError):
            RunnerConfig(cache_dir="x")

    def test_absolute_value_is_accepted(self):
        config = RunnerConfig(cache_dir="/data/cache")

        assert config.cache_dir == "/data/cache"


class TestMicrovmRuntimeRequirements:
    def test_microvm_with_no_vm_fails_naming_vm(self):
        with pytest.raises(ValidationError, match="vm is required"):
            RunnerConfig(local_runtime="microvm")

    def test_microvm_with_vm_but_no_image_fails(self):
        with pytest.raises(ValidationError, match="image is required"):
            RunnerConfig(
                local_runtime="microvm",
                vm=VmSettings(),
                pixi=PixiLayout.from_root("/data/pixi"),
            )

    def test_microvm_with_image_but_no_pixi_fails(self):
        with pytest.raises(ValidationError, match="pixi is required"):
            RunnerConfig(
                local_runtime="microvm",
                vm=VmSettings(image="ghcr.io/example/runner:latest"),
            )

    def test_microvm_with_image_and_pixi_passes(self):
        config = RunnerConfig(
            local_runtime="microvm",
            vm=VmSettings(image="ghcr.io/example/runner:latest"),
            pixi=PixiLayout.from_root("/data/pixi"),
        )

        assert config.vm is not None
        assert config.vm.image == "ghcr.io/example/runner:latest"
        assert config.pixi == PixiLayout.from_root("/data/pixi")

    def test_max_vms_below_one_fails(self):
        with pytest.raises(ValidationError):
            RunnerConfig(max_vms=0)

    def test_vm_field_defaults(self):
        config = RunnerConfig()

        assert config.vm is None
        assert config.max_vms == 1

    def test_non_microvm_runtime_does_not_require_vm(self):
        config = RunnerConfig(local_runtime="unsafe-process")

        assert config.vm is None


class TestHeartbeatInterval:
    def test_defaults_to_five_seconds(self):
        assert RunnerConfig().heartbeat_interval == 5

    def test_zero_fails_validation(self):
        with pytest.raises(ValidationError):
            RunnerConfig(heartbeat_interval=0)

    def test_above_the_staleness_window_margin_fails_validation(self):
        assert RunnerConfig(heartbeat_interval=30).heartbeat_interval == 30
        with pytest.raises(ValidationError):
            RunnerConfig(heartbeat_interval=31)
