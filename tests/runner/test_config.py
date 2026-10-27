from __future__ import annotations

import pytest
from pydantic import ValidationError

from runner.config import RunnerConfig


class TestLocalRuntime:
    def test_defaults_to_disabled(self):
        config = RunnerConfig()

        assert config.local_runtime == "disabled"

    def test_unsafe_process_is_accepted(self):
        config = RunnerConfig(local_runtime="unsafe-process")

        assert config.local_runtime == "unsafe-process"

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


class TestInstallTimeout:
    def test_defaults_to_thirty_minutes(self):
        assert RunnerConfig().install_timeout == 1800

    def test_below_a_minute_fails_validation(self):
        with pytest.raises(ValidationError, match="install_timeout"):
            RunnerConfig(install_timeout=59)

    def test_carries_no_vm_surface(self):
        config = RunnerConfig(local_runtime="microvm")

        assert not hasattr(config, "vm")
        assert not hasattr(config, "max_vms")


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
