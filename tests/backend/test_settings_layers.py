"""The layered settings build: defaults, stored overrides, then the environment."""

import logging

import pytest

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.settings import (
    Settings,
    boot_base,
    build_candidate,
    configured_value,
    current,
    field_default,
    field_source,
    install_layered,
    pinned_fields,
)
from tests.support.settings import BUCKET_ENV, settings_override


def test_env_pins_over_an_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORKER_RUNS", "3")
    boot_base()

    install_layered({"worker_runs": 9}, at_boot=True)

    assert current().worker_runs == 3
    assert field_source("worker_runs") == "env"
    assert "worker_runs" in pinned_fields()


def test_settings_override_pins_like_env() -> None:
    settings_override(worker_runs=3)

    install_layered({"worker_runs": 9}, at_boot=False)

    assert current().worker_runs == 3
    assert field_source("worker_runs") == "env"


def test_override_beats_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WORKER_RUNS", raising=False)
    boot_base()

    install_layered({"worker_runs": 9}, at_boot=True)

    assert current().worker_runs == 9
    assert field_source("worker_runs") == "override"
    assert field_source("worker_tasks") == "default"


def test_boot_override_is_ignored(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv("LOG_FORMAT", raising=False)
    boot_base()
    default = current().log_format

    with caplog.at_level(logging.WARNING):
        install_layered({"log_format": "json", "no_such_field": 1}, at_boot=True)

    assert current().log_format == default
    assert "log_format" in caplog.text
    assert "no_such_field" in caplog.text


def test_out_of_scope_override_is_dropped_at_boot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODE", "local")
    boot_base()

    install_layered({"redis_url": "redis://localhost:6379/0"}, at_boot=True)

    assert current().redis_url is None


def test_restart_override_applies_at_boot_not_on_rebuild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("WORKER_RUNS", raising=False)
    boot_base()
    install_layered({"worker_runs": 5}, at_boot=True)

    install_layered({"worker_runs": 8, "files_inline_fetch_mib": 4}, at_boot=False)

    assert current().worker_runs == 5
    assert configured_value("worker_runs") == 8
    assert current().files_inline_fetch_mib == 4


def test_failing_override_falls_back_at_boot(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for key in ("OIDC_ONLY", "OIDC_ISSUER_URL"):
        monkeypatch.delenv(key, raising=False)
    settings_override(mode="server")

    with caplog.at_level(logging.ERROR):
        install_layered({"oidc_only": True, "worker_runs": 9}, at_boot=True)

    assert current().oidc_only is False
    assert current().worker_runs != 9
    assert "OIDC_ONLY" in caplog.text


def test_failing_override_keeps_the_installed_model_on_rebuild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OIDC_ONLY", raising=False)
    settings_override(mode="server")
    before = install_layered({"worker_runs": 9}, at_boot=True)

    after = install_layered({"oidc_only": True}, at_boot=False)

    assert after is before
    assert current() is before


def test_invalid_env_still_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORKER_RUNS", "many")
    with pytest.raises(ValueError, match="worker_runs"):
        boot_base()


def test_build_candidate_includes_restart_and_installs_nothing() -> None:
    before = current()

    candidate = build_candidate({"worker_runs": 6})

    assert candidate.worker_runs == 6
    assert current() is before


def test_build_candidate_propagates_validation_errors() -> None:
    with pytest.raises(ValueError, match="OIDC_ONLY"):
        build_candidate({"oidc_only": True})


def test_field_default_resolves_per_mode() -> None:
    assert field_default("worker_runs", "local") == Settings(mode="local").worker_runs


def test_settings_module_state_is_cleared_by_install() -> None:
    install_layered({"worker_tasks": 2}, at_boot=True)

    settings_module.install(Settings())

    assert settings_module._overrides == {}
    assert settings_module._boot_restart == {}


def test_server_env_fixture_is_importable() -> None:
    assert "STORE_BUCKET_NAME" in BUCKET_ENV
