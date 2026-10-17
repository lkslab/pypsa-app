"""The settings holder: one process global, built lazily, swappable."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from pypsa_app.backend.settings import Settings, current, install, settings
from tests.helpers.settings import settings_override

_ORIGINAL = current()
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


def test_setattr_lands_on_the_installed_instance(tmp_path: Path) -> None:
    setattr(settings, "data_dir", str(tmp_path))

    assert current().data_dir == str(tmp_path)


def test_override_keeps_patched_explicit_fields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings, "worker_concurrency", 7)
    instance = settings_override(data_dir=str(tmp_path / "d"))

    assert current() is instance
    assert instance.worker_concurrency == 7
    assert instance.data_dir == str(tmp_path / "d")


def test_override_validation_error_propagates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValidationError, match="DATABASE_URL must be a postgresql URL"):
        settings_override(mode="server")


@pytest.mark.xdist_group("settings_holder_restore")
def test_autouse_fixture_restores_installed_instance_part_one() -> None:
    _installed.append(Settings())
    install(_installed[0])
    assert current() is _installed[0]


@pytest.mark.xdist_group("settings_holder_restore")
def test_autouse_fixture_restores_installed_instance_part_two() -> None:
    assert current() is not _installed[0]
    assert current() is _ORIGINAL
