from __future__ import annotations

import pytest
from pydantic import ValidationError

from snakedispatch.config import LauncherConfig, load_config


class TestLoadConfigEnvOverridesYaml:
    def test_env_wins_over_yaml(self, tmp_path, monkeypatch):
        config_path = tmp_path / "config.yaml"
        config_path.write_text("pixi_path: a\n")
        monkeypatch.setenv("SNAKEDISPATCH_PIXI_PATH", "b")

        config = load_config(str(config_path))

        assert config.pixi_path == "b"

    def test_yaml_used_when_env_unset(self, tmp_path, monkeypatch):
        config_path = tmp_path / "config.yaml"
        config_path.write_text("pixi_path: a\n")
        monkeypatch.delenv("SNAKEDISPATCH_PIXI_PATH", raising=False)

        config = load_config(str(config_path))

        assert config.pixi_path == "a"

    def test_missing_file_is_fine_when_env_carries_everything(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("SNAKEDISPATCH_PIXI_PATH", "b")

        config = load_config(str(tmp_path / "does-not-exist.yaml"))

        assert config.pixi_path == "b"

    def test_defaults_apply_with_no_file_and_no_env(self, tmp_path, monkeypatch):
        monkeypatch.delenv("SNAKEDISPATCH_PIXI_PATH", raising=False)

        config = load_config(str(tmp_path / "does-not-exist.yaml"))

        assert config.pixi_path == "pixi"
        assert config.transport == "process"
        assert config.local_runtime == "disabled"

    def test_unknown_key_fails(self, tmp_path):
        config_path = tmp_path / "config.yaml"
        config_path.write_text("not_a_field: 1\n")

        with pytest.raises(ValueError, match="Unknown"):
            load_config(str(config_path))

    def test_reads_config_path_from_env_var_by_default(self, tmp_path, monkeypatch):
        config_path = tmp_path / "config.yaml"
        config_path.write_text("pixi_path: from-yaml\n")
        monkeypatch.setenv("SNAKEDISPATCH_CONFIG", str(config_path))
        monkeypatch.delenv("SNAKEDISPATCH_PIXI_PATH", raising=False)

        config = load_config()

        assert config.pixi_path == "from-yaml"


class TestLauncherConfigSSHRequirement:
    def test_transport_ssh_without_ssh_settings_fails(self, monkeypatch):
        monkeypatch.setenv("SNAKEDISPATCH_TRANSPORT", "ssh")
        monkeypatch.delenv("SNAKEDISPATCH_SSH__HOST", raising=False)
        monkeypatch.delenv("SNAKEDISPATCH_SSH__USER", raising=False)

        with pytest.raises(ValidationError):
            LauncherConfig()

    def test_transport_ssh_with_nested_env_succeeds(self, monkeypatch):
        monkeypatch.setenv("SNAKEDISPATCH_TRANSPORT", "ssh")
        monkeypatch.setenv("SNAKEDISPATCH_SSH__HOST", "hpc.example.com")
        monkeypatch.setenv("SNAKEDISPATCH_SSH__USER", "alice")

        config = LauncherConfig()

        assert config.ssh is not None
        assert config.ssh.host == "hpc.example.com"
        assert config.ssh.user == "alice"

    def test_process_transport_default(self, monkeypatch):
        monkeypatch.delenv("SNAKEDISPATCH_TRANSPORT", raising=False)

        config = LauncherConfig()

        assert config.transport == "process"
        assert config.ssh is None

    def test_ssh_transport_requires_local_runtime_disabled(self, monkeypatch):
        monkeypatch.setenv("SNAKEDISPATCH_TRANSPORT", "ssh")
        monkeypatch.setenv("SNAKEDISPATCH_SSH__HOST", "hpc.example.com")
        monkeypatch.setenv("SNAKEDISPATCH_SSH__USER", "alice")
        monkeypatch.setenv("SNAKEDISPATCH_LOCAL_RUNTIME", "unsafe-process")

        with pytest.raises(ValidationError, match="local_runtime must be 'disabled'"):
            LauncherConfig()

    def test_ssh_transport_with_local_runtime_disabled_passes(self, monkeypatch):
        monkeypatch.setenv("SNAKEDISPATCH_TRANSPORT", "ssh")
        monkeypatch.setenv("SNAKEDISPATCH_SSH__HOST", "hpc.example.com")
        monkeypatch.setenv("SNAKEDISPATCH_SSH__USER", "alice")
        monkeypatch.setenv("SNAKEDISPATCH_LOCAL_RUNTIME", "disabled")

        config = LauncherConfig()

        assert config.local_runtime == "disabled"


class TestLocalRuntime:
    def test_defaults_to_disabled(self, monkeypatch):
        monkeypatch.delenv("SNAKEDISPATCH_LOCAL_RUNTIME", raising=False)

        config = LauncherConfig()

        assert config.local_runtime == "disabled"

    def test_unsafe_process_is_accepted(self, monkeypatch):
        monkeypatch.setenv("SNAKEDISPATCH_LOCAL_RUNTIME", "unsafe-process")

        config = LauncherConfig()

        assert config.local_runtime == "unsafe-process"

    def test_microvm_is_not_yet_available(self, monkeypatch):
        monkeypatch.setenv("SNAKEDISPATCH_LOCAL_RUNTIME", "microvm")

        with pytest.raises(
            ValidationError, match="local_runtime 'microvm' is not yet available"
        ):
            LauncherConfig()

    def test_gvisor_is_rejected_as_an_unknown_literal(self, monkeypatch):
        monkeypatch.setenv("SNAKEDISPATCH_LOCAL_RUNTIME", "gvisor")

        with pytest.raises(ValidationError):
            LauncherConfig()


class TestTransportLiteral:
    def test_local_transport_value_fails_validation(self, tmp_path):
        config_path = tmp_path / "config.yaml"
        config_path.write_text("transport: local\n")

        with pytest.raises(ValueError, match="process"):
            load_config(str(config_path))


class TestCacheDir:
    def test_from_yaml(self, tmp_path, monkeypatch):
        config_path = tmp_path / "config.yaml"
        config_path.write_text("cache_dir: /data/cache\n")
        monkeypatch.delenv("SNAKEDISPATCH_CACHE_DIR", raising=False)

        config = load_config(str(config_path))

        assert config.cache_dir == "/data/cache"

    def test_env_overrides_yaml(self, tmp_path, monkeypatch):
        config_path = tmp_path / "config.yaml"
        config_path.write_text("cache_dir: /data/cache\n")
        monkeypatch.setenv("SNAKEDISPATCH_CACHE_DIR", "/other/cache")

        config = load_config(str(config_path))

        assert config.cache_dir == "/other/cache"

    def test_unset_stays_none(self, tmp_path, monkeypatch):
        monkeypatch.delenv("SNAKEDISPATCH_CACHE_DIR", raising=False)

        config = load_config(str(tmp_path / "does-not-exist.yaml"))

        assert config.cache_dir is None

    def test_relative_value_fails_validation(self, monkeypatch):
        monkeypatch.setenv("SNAKEDISPATCH_CACHE_DIR", "relative/cache")

        with pytest.raises(ValidationError):
            LauncherConfig()
