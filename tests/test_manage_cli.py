"""The `python -m pypsa_app.manage` operator CLI.

Each command opens its own session against `settings.database_url`, so tests
just monkeypatch that to an isolated sqlite file and invoke through
`click.testing.CliRunner` -- no app boot involved.
"""

from pathlib import Path

import pytest
from click.testing import CliRunner

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.database import new_session
from pypsa_app.backend.services import runtime_settings
from pypsa_app.manage import cli


@pytest.fixture
def db_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """An isolated sqlite database the CLI's own migration step creates."""
    url = f"sqlite:///{tmp_path}/manage-test.db"
    monkeypatch.setattr(settings_module.settings, "database_url", url)
    return url


def _override_row(db_url: str) -> str | None:
    del db_url  # settings.database_url is already pointed here
    with new_session() as db:
        return runtime_settings.get_value(
            db, runtime_settings.KEY_PASSWORD_LOGIN_OVERRIDE
        )


def test_enable_sets_the_override_row(db_url: str) -> None:
    result = CliRunner().invoke(cli, ["enable-password-login"])

    assert result.exit_code == 0, result.output
    assert _override_row(db_url) == "true"
    assert "password_login_enabled: True" in result.output


def test_disable_deletes_the_override_row(db_url: str) -> None:
    CliRunner().invoke(cli, ["enable-password-login"])

    result = CliRunner().invoke(cli, ["disable-password-login"])

    assert result.exit_code == 0, result.output
    assert _override_row(db_url) is None


def test_disable_is_a_noop_on_an_already_absent_row(db_url: str) -> None:
    result = CliRunner().invoke(cli, ["disable-password-login"])

    assert result.exit_code == 0, result.output
    assert _override_row(db_url) is None


def test_disable_echoes_effective_state_under_oidc_only(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module.settings, "oidc_only", True)
    CliRunner().invoke(cli, ["enable-password-login"])

    result = CliRunner().invoke(cli, ["disable-password-login"])

    assert result.exit_code == 0, result.output
    assert "password_login_enabled: False" in result.output


def test_enable_is_idempotent(db_url: str) -> None:
    first = CliRunner().invoke(cli, ["enable-password-login"])
    second = CliRunner().invoke(cli, ["enable-password-login"])

    assert first.exit_code == 0
    assert second.exit_code == 0
    assert _override_row(db_url) == "true"


def test_enable_works_against_an_already_migrated_database(db_url: str) -> None:
    """The command's own migration step is safe to run twice."""
    CliRunner().invoke(cli, ["enable-password-login"])

    result = CliRunner().invoke(cli, ["enable-password-login"])

    assert result.exit_code == 0, result.output
