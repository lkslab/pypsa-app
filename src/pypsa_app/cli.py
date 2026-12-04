"""Command-line interface for PyPSA App.

`pypsa-app [TARGET]` is shorthand for `pypsa-app serve [TARGET]`. TARGET, if
given, is registered as a project (a directory) or opened as a new project
holding it (a network file) before the server starts. `pypsa-app manage` holds
operator maintenance commands that never serve.
"""

import json
import os
import sys
import threading
import typing
import urllib.error
import urllib.request
import webbrowser
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import click
import uvicorn

if typing.TYPE_CHECKING:
    from pypsa_app.backend.services.runtime_settings import FieldView

VERSION = version("pypsa-app")

# The `src` directory holding this package, the one tree `--reload` watches.
SOURCE_ROOT = Path(__file__).resolve().parent.parent

# Poll interval and give-up timeout before opening the browser.
BROWSER_POLL_SECONDS = 0.25
BROWSER_READY_TIMEOUT = 30.0

_INFO_ENV_KEYS = ("DATA_DIR", "DATABASE_URL", "REDIS_URL")


def _redact_url(value: str) -> str:
    """Mask the password in a URL's userinfo, returning anything else unchanged."""
    parts = urlsplit(value)
    if not parts.netloc or parts.password is None:
        return value
    userinfo, _, hostport = parts.netloc.rpartition("@")
    user = userinfo.split(":", 1)[0]
    return urlunsplit(parts._replace(netloc=f"{user}:***@{hostport}"))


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
        click.echo(f"  {key}: {_redact_url(os.getenv(key, '(not set)'))}")

    click.echo("=" * 60)
    ctx.exit()


class _DefaultGroup(click.Group):
    """A group that runs `serve` unless the first argument names a command."""

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        if not args or args[0] not in {*self.commands, *ctx.help_option_names}:
            args = ["serve", *args]
        return super().parse_args(ctx, args)


@click.group(
    cls=_DefaultGroup,
    help=(
        "Run the PyPSA app. With no command, runs `serve`; "
        "see `pypsa-app serve --help`."
    ),
)
def main() -> None:
    pass


@main.command(
    epilog="Operator maintenance commands: pypsa-app manage --help",
)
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
def serve(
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

    from pydantic import ValidationError  # noqa: PLC0415

    from pypsa_app.backend.settings import Settings  # noqa: PLC0415

    # A fresh instance, not installed, so the app factory still builds its own.
    # It reads `.env` the way the app does, so the two agree on the mode.
    try:
        app_settings = Settings()
    except ValidationError as exc:
        raise click.ClickException(str(exc)) from exc
    public = app_settings.serves_publicly

    if target is not None:
        if public:
            msg = "TARGET is local-mode only; a server registers through its API"
            raise click.UsageError(msg)
        _register(target.expanduser().resolve())

    if host is None:
        host = "0.0.0.0" if public else "127.0.0.1"  # noqa: S104

    url = f"http://{host}:{port}/"
    click.echo(f"   App: {url}")
    click.echo(f"   API docs: {url}docs")
    click.echo(f"\n   Database: {_redact_url(app_settings.database_url)}")

    if not public and not no_browser:
        # Daemon, so a failed start does not leave the waiter hanging.
        opener = threading.Thread(target=_open_when_ready, args=[url], daemon=True)
        opener.start()

    # Watch only the source tree: workflow checkouts under the data dir carry
    # their own .py files, and an edit there must not restart the server.
    uvicorn.run(
        "pypsa_app.backend.main:create_app",
        factory=True,
        host=host,
        port=port,
        reload=reload,
        reload_dirs=[str(SOURCE_ROOT)] if reload else None,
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
    from pypsa_app.backend.database import new_session  # noqa: PLC0415
    from pypsa_app.backend.errors import (  # noqa: PLC0415
        ForbiddenError,
        NotFoundError,
        UnprocessableError,
    )
    from pypsa_app.backend.migrations import prepare_database  # noqa: PLC0415
    from pypsa_app.backend.observability.bootstrap import bootstrap  # noqa: PLC0415
    from pypsa_app.backend.services.projects import local  # noqa: PLC0415
    from pypsa_app.backend.settings import settings  # noqa: PLC0415
    from pypsa_app.backend.workdir.record import (  # noqa: PLC0415
        ACCEPTED_SOURCE_SUFFIXES,
        SUPPORTED_SOURCE_SUFFIXES,
    )

    bootstrap(settings)
    if not target.is_dir() and target.suffix.lower() not in SUPPORTED_SOURCE_SUFFIXES:
        msg = (
            f"TARGET must be a directory or one of {ACCEPTED_SOURCE_SUFFIXES}: {target}"
        )
        raise click.UsageError(msg)

    # A drifted database is refused before the CLI writes a project or network
    # row into it.
    prepare_database()

    with new_session() as db:
        user = ensure_system_user(db)
        try:
            if target.is_dir():
                project = local.register_project_dir(db, target, user)
                click.echo(f"   Project: {project.name} ({target})")
            else:
                project = local.open_network_file(db, target, user)
                click.echo(f"   Project: {project.name} ({target})")
        except (ForbiddenError, NotFoundError, UnprocessableError) as exc:
            raise click.ClickException(str(exc)) from exc


@main.group()
def manage() -> None:
    """Operator commands for a pypsa-app server-mode deployment.

    They open a session against `DATABASE_URL` and never serve.
    """


def _prepare_db() -> None:
    """Create the data dir, upgrade to head, refuse a drifted schema and install the
    stored overrides."""
    from pypsa_app.backend.database import new_session  # noqa: PLC0415
    from pypsa_app.backend.migrations import prepare_database  # noqa: PLC0415
    from pypsa_app.backend.observability.bootstrap import bootstrap  # noqa: PLC0415
    from pypsa_app.backend.services import runtime_settings  # noqa: PLC0415
    from pypsa_app.backend.settings import settings  # noqa: PLC0415

    bootstrap(settings)
    prepare_database()
    with new_session() as db:
        runtime_settings.reload(db, at_boot=True)


@manage.group("settings")
def settings_group() -> None:
    """List, read, set and unset stored settings."""


def _refused(exc: Exception) -> click.ClickException:
    return click.ClickException(getattr(exc, "detail", None) or str(exc))


def _wants_text(name: str) -> bool:
    from pypsa_app.backend.settings import Settings  # noqa: PLC0415

    annotation = Settings.model_fields[name].annotation
    return annotation is str or set(typing.get_args(annotation)) == {str, type(None)}


def _shown(name: str, value: object) -> str:
    """Repr a setting's value with secrets and URL passwords masked."""
    from pypsa_app.backend.settings import FIELD_SECRETS  # noqa: PLC0415

    if value and name in FIELD_SECRETS:
        return repr("***")
    if isinstance(value, str):
        return repr(_redact_url(value))
    return repr(value)


def _view(name: str) -> "FieldView":
    from pypsa_app.backend.services import runtime_settings  # noqa: PLC0415

    for view in runtime_settings.describe():
        if view.name == name:
            return view
    msg = f"{name}: no such setting"
    raise click.ClickException(msg)


@settings_group.command("list")
def settings_list() -> None:
    """Print every setting with its value, source and class."""
    from pypsa_app.backend.services import runtime_settings  # noqa: PLC0415

    _prepare_db()
    for v in runtime_settings.describe():
        pinned = " (pinned by the environment)" if v.pinned else ""
        click.echo(
            f"{v.name} {_shown(v.name, v.value)} {v.source} {v.editable}{pinned}"
        )


@settings_group.command("get")
@click.argument("field")
def settings_get(field: str) -> None:
    """Print a setting's value, source, default, class and scope."""
    _prepare_db()
    v = _view(field)
    click.echo(f"value: {_shown(field, v.value)}")
    click.echo(f"source: {v.source}")
    click.echo(f"default: {_shown(field, v.default)}")
    click.echo(f"class: {v.editable}")
    click.echo(f"scope: {v.scope}")


@settings_group.command("set")
@click.argument("field")
@click.argument("value")
def settings_set(field: str, value: str) -> None:
    """Store FIELD as VALUE. Text fields take it as is, others parse it as JSON."""
    from pypsa_app.backend.database import new_session  # noqa: PLC0415
    from pypsa_app.backend.errors import UnprocessableError  # noqa: PLC0415
    from pypsa_app.backend.services import runtime_settings  # noqa: PLC0415

    _prepare_db()
    parsed: object = value
    if field in _field_names() and not _wants_text(field):
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = value
    with new_session() as db:
        try:
            report = runtime_settings.write(db, {field: parsed}, actor="cli")
        except UnprocessableError as exc:
            raise _refused(exc) from exc
    click.echo(f"{field}: {_shown(field, _view(field).value)}")
    if report.changed.get(field) == "restart":
        click.echo("applies after a restart")


@settings_group.command("unset")
@click.argument("field")
def settings_unset(field: str) -> None:
    """Drop FIELD's stored override so it falls back to its default."""
    from pypsa_app.backend.database import new_session  # noqa: PLC0415
    from pypsa_app.backend.errors import UnprocessableError  # noqa: PLC0415
    from pypsa_app.backend.services import runtime_settings  # noqa: PLC0415

    _prepare_db()
    with new_session() as db:
        try:
            report = runtime_settings.unset(db, field, actor="cli")
        except UnprocessableError as exc:
            raise _refused(exc) from exc
    if any(v.name == field for v in runtime_settings.describe()):
        click.echo(f"{field}: {_shown(field, _view(field).value)}")
    else:
        # Retired fields are hidden from the view, but a stale row can still be dropped.
        click.echo(f"{field}: unset")
    if report.changed.get(field) == "restart":
        click.echo("applies after a restart")


def _field_names() -> frozenset[str]:
    from pypsa_app.backend.settings import Settings  # noqa: PLC0415

    return frozenset(Settings.model_fields)


@manage.command("publish-all")
def publish_all() -> None:
    """Publish every provisioned project's workdir as a snapshot (server mode)."""
    import sqlalchemy as sa  # noqa: PLC0415

    from pypsa_app.backend.database import new_session  # noqa: PLC0415
    from pypsa_app.backend.models import Project  # noqa: PLC0415
    from pypsa_app.backend.services.projects import publish  # noqa: PLC0415
    from pypsa_app.backend.settings import settings  # noqa: PLC0415
    from pypsa_app.backend.workdir.paths import project_dir  # noqa: PLC0415

    if not settings.store_bucket_enabled:
        msg = "publish-all needs MODE=server"
        raise click.UsageError(msg)
    _prepare_db()
    with new_session() as db:
        projects = [
            (p.id, project_dir(p))
            for p in db.scalars(sa.select(Project).where(Project.path.is_(None)))
        ]
    failed = 0
    for project_id, workdir in projects:
        if not workdir.is_dir():
            continue
        try:
            result = publish.publish_project(project_id, cause="backfill")
        except Exception as exc:  # noqa: BLE001 one project's failure must not stop the rest
            failed += 1
            click.echo(f"{project_id}: failed: {exc}")
            continue
        if result.written:
            click.echo(f"{project_id}: published version {result.version}")
        else:
            click.echo(f"{project_id}: unchanged")
    if failed:
        msg = f"{failed} of {len(projects)} projects failed"
        raise click.ClickException(msg)


if __name__ == "__main__":
    main()
