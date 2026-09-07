"""Operator CLI for server-mode maintenance tasks.

Run as ``python -m pypsa_app.manage``, distinct from ``cli.py`` since it
never serves, it just opens a session against `settings.database_url` and
mutates it, so it works unattended (``docker compose exec api python -m
pypsa_app.manage ...``) without booting the app.
"""

import click

from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.migrations import run_migrations, verify_schema
from pypsa_app.backend.services import runtime_settings


def _prepare_db() -> None:
    """Upgrade to head and refuse to touch a schema this build does not describe.

    Mirrors the app's own boot sequence (`backend.main._prepare_database`), so
    the command is safe to run standalone against an already-migrated database
    and loud about one that has drifted.
    """
    run_migrations()
    verify_schema(get_engine())


def _echo_state() -> None:
    with new_session() as db:
        enabled = runtime_settings.password_login_enabled(db)
    click.echo(f"password_login_enabled: {enabled}")


@click.group()
def cli() -> None:
    """Operator commands for a running pypsa-app server-mode deployment."""


@cli.command("enable-password-login")
def enable_password_login() -> None:
    """Set the runtime override so password login works even under OIDC-only.

    The dead-IdP recovery path, flips the override row back on regardless of
    `OIDC_ONLY`.
    """
    _prepare_db()
    with new_session() as db:
        runtime_settings.set_value(
            db, runtime_settings.KEY_PASSWORD_LOGIN_OVERRIDE, "true"
        )
    _echo_state()


@cli.command("disable-password-login")
def disable_password_login() -> None:
    """Delete the runtime override, returning to `OIDC_ONLY`'s configured behavior."""
    _prepare_db()
    with new_session() as db:
        runtime_settings.set_value(
            db, runtime_settings.KEY_PASSWORD_LOGIN_OVERRIDE, None
        )
    _echo_state()


if __name__ == "__main__":
    cli()
