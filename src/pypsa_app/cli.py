"""Command-line interface for PyPSA App.

One command, `pypsa-app [TARGET]`. TARGET, if given, is registered as a
project (a directory) or a network (a network file) before the server starts.
"""

import os
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from importlib.metadata import version
from pathlib import Path

import click
import uvicorn

VERSION = version("pypsa-app")

# Poll the server this often, and give up waiting after this long, before
# opening the browser. uvicorn only answers once lifespan startup (migrations,
# Prefect, snakedispatch) is done, so a reply means the app is actually ready.
BROWSER_POLL_SECONDS = 0.25
BROWSER_READY_TIMEOUT = 30.0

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

    TARGET is a workflow checkout to adopt as a project, or a network file
    (.nc, .h5, .xlsx) to register as a network. Local mode only, a server
    registers through its API.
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

    # Pins the address the agent service dials back on, resolved once here
    # rather than per request. Harmless to set in server mode too (only local
    # mode reads it), and it must survive the --reload subprocess, so it goes
    # through the environment rather than an in-process value.
    loopback_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host  # noqa: S104
    if ":" in loopback_host:  # a literal IPv6 address needs bracketing in a URL
        loopback_host = f"[{loopback_host}]"
    os.environ["PYPSA_APP_LOCAL_APP_URL"] = f"http://{loopback_host}:{port}"

    if not server_mode and not no_browser:
        # Daemon, so a start that dies (an occupied port, say) exits right away
        # instead of leaving the waiter hanging.
        opener = threading.Thread(target=_open_when_ready, args=[url], daemon=True)
        opener.start()

    uvicorn.run(
        "pypsa_app.backend.main:app",
        host=host,
        port=port,
        reload=reload,
    )


def _open_when_ready(url: str) -> None:
    """Open the browser once the server answers, or after a timeout."""
    import time  # noqa: PLC0415

    deadline = time.monotonic() + BROWSER_READY_TIMEOUT
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(url, timeout=1).close()  # noqa: S310 fixed localhost url
            break
        except (urllib.error.URLError, OSError):
            time.sleep(BROWSER_POLL_SECONDS)
    webbrowser.open(url)


def _register(target: Path) -> None:
    """Adopt ``target`` before the server starts, or exit saying why not.

    Imports are local so `--version` and `--info` never pay for them.
    """
    from pypsa_app.backend.auth.authenticate import ensure_system_user  # noqa: PLC0415
    from pypsa_app.backend.database import get_engine, new_session  # noqa: PLC0415
    from pypsa_app.backend.errors import RegistrationError  # noqa: PLC0415
    from pypsa_app.backend.migrations import (  # noqa: PLC0415
        run_migrations,
        verify_schema,
    )
    from pypsa_app.backend.services.networks import registration  # noqa: PLC0415
    from pypsa_app.backend.services.projects import (  # noqa: PLC0415
        registry as project_registry,
    )
    from pypsa_app.backend.services.projects.project import (  # noqa: PLC0415
        ensure_personal_project,
    )
    from pypsa_app.backend.services.record import (  # noqa: PLC0415
        ACCEPTED_SOURCE_SUFFIXES,
        SUPPORTED_SOURCE_SUFFIXES,
    )
    from pypsa_app.backend.settings import settings  # noqa: PLC0415
    from pypsa_app.backend.utils.validation import InvalidPathError  # noqa: PLC0415

    if not target.is_dir() and target.suffix.lower() not in SUPPORTED_SOURCE_SUFFIXES:
        msg = (
            f"TARGET must be a directory or one of {ACCEPTED_SOURCE_SUFFIXES}: {target}"
        )
        raise click.UsageError(msg)

    settings.networks_path.mkdir(parents=True, exist_ok=True)
    run_migrations()
    # A drifted database is refused before the CLI writes a project or network
    # row into it.
    verify_schema(get_engine())

    with new_session() as db:
        user = ensure_system_user(db)
        try:
            if target.is_dir():
                project = project_registry.register_project_dir(db, target, user)
                click.echo(f"   Project: {project.name} ({target})")
            else:
                personal_project = ensure_personal_project(db, user)
                imported = registration.register_network_path(
                    db, target, user, personal_project
                )
                click.echo(f"   Network: {imported.name} ({target})")
        except (RegistrationError, InvalidPathError) as exc:
            raise click.ClickException(str(exc)) from exc


if __name__ == "__main__":
    main()
