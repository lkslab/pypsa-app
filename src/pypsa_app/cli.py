"""Command-line interface for PyPSA App.

One command, `pypsa-app [TARGET]`, because starting the app is the only thing
anyone ever wants from it. An optional TARGET -- a workflow checkout to adopt as
a project, or a `.nc` file to register as a network -- is registered before the
server comes up, so `pypsa-app ~/my-study` both opens the app and lands the user
inside the thing they pointed at.
"""

import os
import sys
import threading
import webbrowser
from importlib.metadata import version
from pathlib import Path

import click
import uvicorn

VERSION = version("pypsa-app")

# Long enough for uvicorn to be listening, short enough to feel immediate.
BROWSER_DELAY_SECONDS = 1.0

_INFO_ENV_KEYS = ("DATA_DIR", "DATABASE_URL", "REDIS_URL")


def _show_info(ctx: click.Context, _param: click.Parameter, value: bool) -> None:  # noqa: FBT001 Click passes the flag's value positionally
    """Print installation info and exit, without importing the backend."""
    if not value or ctx.resilient_parsing:
        return

    click.echo("PyPSA Web App - Installation Info")
    click.echo("=" * 60)
    click.echo(f"Version: {VERSION}")
    click.echo(f"Python: {sys.version.split()[0]}")
    click.echo(f"Python executable: {sys.executable}")

    click.echo("\nEnvironment variables:")
    for key in _INFO_ENV_KEYS:
        click.echo(f"  {key}: {os.getenv(key, '(not set)')}")

    click.echo("=" * 60)
    ctx.exit()


@click.command()
@click.version_option(version=VERSION, prog_name="pypsa-app")
@click.argument(
    "target",
    required=False,
    type=click.Path(path_type=Path),
)
@click.option(
    "--host",
    default=None,
    help="Host to bind to (default: 0.0.0.0 in server mode, 127.0.0.1 otherwise)",
)
@click.option(
    "--port", default=8000, type=int, help="Port to bind to", show_default=True
)
@click.option(
    "--data-dir",
    type=click.Path(path_type=Path),
    help="Override the directory for application data and network files",
)
@click.option("--reload", is_flag=True, help="Enable auto-reload on code changes")
@click.option(
    "--no-browser", is_flag=True, help="Do not open a browser window on startup"
)
@click.option(
    "--info",
    is_flag=True,
    is_eager=True,
    expose_value=False,
    callback=_show_info,
    help="Show information about the installation and exit",
)
def main(
    target: Path | None,
    host: str | None,
    port: int,
    data_dir: Path | None,
    reload: bool,  # noqa: FBT001 Click maps the --reload flag to this callback param
    no_browser: bool,  # noqa: FBT001 same for --no-browser
) -> None:
    """Start the PyPSA app, registering TARGET first if one is given.

    TARGET is a workflow checkout to adopt as a project or a `.nc` file to
    register as a network. Local mode only: a server deployment registers
    through its API instead.
    """
    if data_dir:
        os.environ["DATA_DIR"] = str(data_dir)

    server_mode = os.getenv("MODE", "local").strip().lower() == "server"

    if target is not None:
        if server_mode:
            msg = "TARGET is local-mode only; a server registers through its API"
            raise click.UsageError(msg)
        _register(target.expanduser().resolve())

    if host is None:
        host = "0.0.0.0" if server_mode else "127.0.0.1"  # noqa: S104

    url = f"http://{host}:{port}/"
    click.echo(f"   App: {url}")
    click.echo(f"   API docs: {url}docs")
    click.echo(f"\n   Database: {os.getenv('DATABASE_URL', 'Not configured')}")

    if not server_mode and not no_browser:
        # Scheduled off the main thread, which uvicorn.run is about to take over
        # for good. Daemon, so a start that dies (an occupied port, say) exits
        # right away instead of waiting on the timer.
        opener = threading.Timer(BROWSER_DELAY_SECONDS, webbrowser.open, [url])
        opener.daemon = True
        opener.start()

    uvicorn.run(
        "pypsa_app.backend.main:app",
        host=host,
        port=port,
        reload=reload,
    )


def _register(target: Path) -> None:
    """Adopt ``target`` before the server starts, or exit saying why not.

    The backend imports sit in here rather than at module level so `--version`,
    `--info` and a plain start never pay for them. The bootstrap mirrors the
    app's own startup: make the data dir, migrate, resolve the implicit user.
    """
    if not target.is_dir() and target.suffix != ".nc":
        msg = f"TARGET must be a directory or a .nc file: {target}"
        raise click.UsageError(msg)

    from pypsa_app.backend.alembic import run_migrations  # noqa: PLC0415
    from pypsa_app.backend.auth.authenticate import ensure_system_user  # noqa: PLC0415
    from pypsa_app.backend.database import new_session  # noqa: PLC0415
    from pypsa_app.backend.services import network, project_registry  # noqa: PLC0415
    from pypsa_app.backend.settings import settings  # noqa: PLC0415
    from pypsa_app.backend.utils.validation import InvalidPathError  # noqa: PLC0415

    settings.networks_path.mkdir(parents=True, exist_ok=True)
    run_migrations()

    with new_session() as db:
        user = ensure_system_user(db)
        try:
            if target.is_dir():
                project = project_registry.register_project_dir(db, target, user)
                click.echo(f"   Project: {project.name} ({target})")
            else:
                imported = network.register_network_path(db, target, user)
                click.echo(f"   Network: {imported.network.name} ({target})")
        except (
            project_registry.RegistrationError,
            network.NetworkRegistrationError,
            InvalidPathError,
        ) as exc:
            raise click.ClickException(str(exc)) from exc


if __name__ == "__main__":
    main()
