"""The settings holder: one process global, built lazily, swappable."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from pypsa_app.backend.settings import Settings, current, install, settings
from tests.helpers.settings import settings_override

_installed: list[Settings] = []


def test_import_builds_no_instance() -> None:
    code = (
        "import pypsa_app.backend.settings as s\n"
        "from pydantic import ValidationError\n"
        "try:\n"
        "    s.settings.mode\n"
        "except ValidationError:\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(1)\n"
    )
    env = {**os.environ, "MODE": "bogus"}
    result = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr.decode()


def test_install_makes_the_holder_forward() -> None:
    other = Settings(mode="local")
    install(other)

    assert current() is other
    assert settings.mode is other.mode


def test_override_keeps_earlier_explicit_fields(tmp_path: Path) -> None:
    settings_override(worker_runs=7)
    instance = settings_override(data_dir=str(tmp_path / "d"))

    assert current() is instance
    assert instance.worker_runs == 7
    assert instance.data_dir == str(tmp_path / "d")


def test_override_validation_error_propagates() -> None:
    with pytest.raises(ValidationError, match=r"REDIS_URL.*MODE=local"):
        settings_override(redis_url="redis://localhost:6379/0")


@pytest.mark.xdist_group("settings_holder_restore")
def test_autouse_fixture_restores_installed_instance_part_one() -> None:
    _installed.append(Settings(worker_runs=7))
    install(_installed[0])
    assert current() is _installed[0]


@pytest.mark.xdist_group("settings_holder_restore")
def test_autouse_fixture_restores_installed_instance_part_two() -> None:
    assert current() is not _installed[0]
    assert "worker_runs" not in current().model_fields_set


def test_installed_settings_reject_attribute_writes() -> None:
    with pytest.raises(ValidationError):
        current().mode = "server"
    with pytest.raises(AttributeError):
        settings.mode = "server"


def test_derived_database_url_is_not_an_explicit_field() -> None:
    instance = settings_override(data_dir="/tmp/derived")

    assert "database_url" not in instance.model_fields_set
    assert instance.database_url.startswith("sqlite:///")
    assert "database_url" not in settings_override().model_fields_set
