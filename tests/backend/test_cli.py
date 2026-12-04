"""Tests for the `pypsa-app` CLI: `serve` by default, plus the `manage` group.

All tests patch uvicorn and the registration services and check what was decided, not
that a server ran. The occupied-port test instead spawns a real subprocess, to confirm
uvicorn's bind failure actually exits the process.
"""

import os
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.projects.local import (
    open_network_file as real_open_network_file,
)
from pypsa_app.backend.settings import (
    Settings,
    out_of_scope_fields,
    settings,
)
from pypsa_app.cli import SOURCE_ROOT, _redact_url, main
from tests.support.git import mark_checkout
from tests.support.settings import BUCKET_ENV, settings_override


@pytest.fixture(autouse=True)
def _isolate_env():
    """Fully restore os.environ, since the command writes to it directly."""
    saved = dict(os.environ)
    for key in ("MODE", "DATA_DIR", *(f.upper() for f in out_of_scope_fields("local"))):
        os.environ.pop(key, None)
    yield
    os.environ.clear()
    os.environ.update(saved)


@pytest.fixture
def cli(tmp_path: Path):
    """Invoke the CLI with its outside edges patched.

    Patches at source modules since the command imports them lazily, and overrides
    `data_dir` through `settings_override`. Yields `invoke(*args, exit_code=0)`, a
    namespace of the mocks plus the click result.
    """
    settings_override(data_dir=str(tmp_path / "cli-data"))
    with (
        patch("pypsa_app.cli.uvicorn.run") as uvicorn_run,
        patch("pypsa_app.cli.threading.Thread") as thread,
        patch("pypsa_app.backend.migrations.run_migrations") as run_migrations,
        patch("pypsa_app.backend.migrations.verify_schema") as verify_schema,
        patch("pypsa_app.backend.database.new_session", MagicMock()),
        patch("pypsa_app.backend.auth.authenticate.ensure_system_user"),
        patch(
            "pypsa_app.backend.services.projects.local.register_project_dir"
        ) as register_dir,
        patch(
            "pypsa_app.backend.services.projects.local.open_network_file"
        ) as register_nc,
    ):
        register_dir.return_value = SimpleNamespace(name="proj")
        register_nc.return_value = SimpleNamespace(name="net")
        calls = SimpleNamespace(
            uvicorn=uvicorn_run,
            thread=thread,
            migrations=run_migrations,
            verify=verify_schema,
            project=register_dir,
            network=register_nc,
            result=None,
        )

        def invoke(*args, exit_code=0):
            result = CliRunner().invoke(main, [str(a) for a in args])
            assert result.exit_code == exit_code, result.output or result.exception
            calls.result = result
            return calls

        invoke.calls = calls
        yield invoke


def browser_url(calls):
    """The URL the command scheduled a browser for, or None if it scheduled none."""
    if not calls.thread.call_args_list:
        return None
    kwargs = calls.thread.call_args.kwargs
    assert kwargs["target"].__name__ == "_open_when_ready"
    assert kwargs["daemon"] is True
    assert calls.thread.return_value.start.called
    return kwargs["args"][0]


# --- serving ---------------------------------------------------------------


def test_bare_invocation_serves_and_opens_browser_in_local(cli):
    calls = cli()
    assert calls.uvicorn.call_args.args[0] == "pypsa_app.backend.main:create_app"
    assert calls.uvicorn.call_args.kwargs["factory"] is True
    assert calls.uvicorn.call_args.kwargs["host"] == "127.0.0.1"
    assert calls.uvicorn.call_args.kwargs["port"] == 8000
    assert browser_url(calls) == "http://127.0.0.1:8000/"


def test_server_mode_binds_all_interfaces_and_opens_no_browser(cli):
    os.environ.update(MODE="server", **BUCKET_ENV)
    calls = cli()
    assert calls.uvicorn.call_args.kwargs["host"] == "0.0.0.0"
    assert browser_url(calls) is None


def test_mode_local_in_env_binds_loopback_and_opens_browser(cli):
    os.environ["MODE"] = "local"
    calls = cli()
    assert calls.uvicorn.call_args.kwargs["host"] == "127.0.0.1"
    assert browser_url(calls) == "http://127.0.0.1:8000/"


def test_no_browser_flag_suppresses_the_browser(cli):
    calls = cli("--no-browser")
    assert calls.uvicorn.called
    assert browser_url(calls) is None


def test_explicit_host_wins_over_server_mode(cli):
    os.environ.update(MODE="server", **BUCKET_ENV)
    calls = cli("--host", "192.0.2.10")
    assert calls.uvicorn.call_args.kwargs["host"] == "192.0.2.10"


def test_explicit_host_wins_in_local(cli):
    calls = cli("--host", "192.0.2.10", "--no-browser")
    assert calls.uvicorn.call_args.kwargs["host"] == "192.0.2.10"


def test_port_and_reload_reach_uvicorn(cli):
    calls = cli("--port", 9100, "--reload", "--no-browser")
    assert calls.uvicorn.call_args.kwargs["port"] == 9100
    assert calls.uvicorn.call_args.kwargs["reload"] is True
    assert calls.uvicorn.call_args.kwargs["reload_dirs"] == [str(SOURCE_ROOT)]


def test_data_dir_flag_sets_data_dir_env(cli, tmp_path: Path):
    cli("--data-dir", tmp_path, "--no-browser")
    assert os.environ["DATA_DIR"] == str(tmp_path)


def test_sets_no_server_only_env_vars_in_local(cli, tmp_path: Path):
    """The command must not export a var that MODE=local's Settings() rejects."""
    cli("--port", 9000, "--data-dir", tmp_path, "--no-browser")
    leaked = out_of_scope_fields("local") & {k.lower() for k in os.environ}
    assert not leaked

    # The documented startup path must actually construct without raising.
    Settings()


def test_serve_subcommand_reaches_uvicorn_like_the_bare_form(cli):
    calls = cli("serve", "--port", 9100, "--no-browser")
    assert calls.uvicorn.call_args.args[0] == "pypsa_app.backend.main:create_app"
    assert calls.uvicorn.call_args.kwargs["port"] == 9100


def test_reload_without_subcommand_routes_to_serve(cli):
    calls = cli("--reload", "--no-browser")
    assert calls.uvicorn.call_args.kwargs["reload"] is True


def test_help_lists_serve_and_manage():
    result = CliRunner().invoke(main, ["--help"])
    assert result.exit_code == 0
    assert "serve" in result.output
    assert "manage" in result.output


# --- --info / --version ----------------------------------------------------


def test_info_prints_version_and_exits_without_serving(cli):
    calls = cli("--info")
    assert "Version:" in calls.result.output
    assert "DATA_DIR" in calls.result.output
    assert "DATABASE_URL" in calls.result.output
    assert "REDIS_URL" in calls.result.output
    assert not calls.uvicorn.called


def test_info_shows_not_set_for_an_unset_key(cli):
    calls = cli("--info")
    assert "REDIS_URL: (not set)" in calls.result.output
    assert not calls.uvicorn.called


def test_database_password_is_masked_in_banner_and_info(cli):
    os.environ.update(MODE="server", **BUCKET_ENV)
    os.environ["DATABASE_URL"] = "postgresql://u:secret@h/db"
    for args in (["--no-browser"], ["--info"]):
        output = cli(*args).result.output
        assert "secret" not in output
        assert "postgresql://u:***@h/db" in output


def test_redis_password_is_masked_in_info(cli):
    os.environ["REDIS_URL"] = "redis://:pw@r:6379/0"
    output = cli("--info").result.output
    assert "redis://:***@r:6379/0" in output
    assert ":pw@" not in output


def test_banner_shows_derived_sqlite_url_in_local(
    cli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    output = cli("--data-dir", tmp_path, "--no-browser").result.output
    assert f"sqlite:///{tmp_path.resolve()}/pypsa-app.db" in output
    assert "Not configured" not in output


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("postgresql://u:secret@h/db", "postgresql://u:***@h/db"),
        ("redis://:pw@r:6379/0", "redis://:***@r:6379/0"),
        ("postgresql://u@h/db", "postgresql://u@h/db"),
        ("sqlite:////data/pypsa-app.db", "sqlite:////data/pypsa-app.db"),
        ("(not set)", "(not set)"),
        (
            "postgresql://u:p@ss@Db.Example:5432/x?sslmode=require",
            "postgresql://u:***@Db.Example:5432/x?sslmode=require",
        ),
    ],
    ids=["user-password", "empty-user", "no-password", "sqlite", "not-set", "query"],
)
def test_redact_url(value: str, expected: str):
    assert _redact_url(value) == expected


def test_version_exits_without_serving(cli):
    calls = cli("--version")
    assert not calls.uvicorn.called


# --- TARGET registration ---------------------------------------------------


def test_directory_target_registers_a_project_then_serves(cli, tmp_path: Path):
    workdir = tmp_path / "study"
    mark_checkout(workdir)
    calls = cli(workdir, "--no-browser")

    assert calls.migrations.called
    assert calls.project.call_args.args[1] == workdir
    assert not calls.network.called
    assert calls.uvicorn.called


def _migrate_verify_order(calls) -> MagicMock:
    """A parent mock recording the migrate and verify calls in one ordered list."""
    parent = MagicMock()
    parent.attach_mock(calls.migrations, "migrate")
    parent.attach_mock(calls.verify, "verify")
    return parent


def test_register_creates_data_dir_then_migrates_then_verifies(cli, tmp_path: Path):
    workdir = tmp_path / "study"
    mark_checkout(workdir)
    order = _migrate_verify_order(cli.calls)
    dir_at_migrate: list[bool] = []
    cli.calls.migrations.side_effect = lambda: dir_at_migrate.append(
        settings.data_dir_path.is_dir()
    )

    cli(workdir, "--no-browser")

    assert [name for name, *_ in order.mock_calls] == ["migrate", "verify"]
    assert dir_at_migrate == [True]


def test_relative_directory_target_is_registered_absolute(cli, tmp_path: Path):
    workdir = tmp_path / "study"
    mark_checkout(workdir)
    with CliRunner().isolated_filesystem(temp_dir=tmp_path) as cwd:
        calls = cli(Path(os.path.relpath(workdir, cwd)), "--no-browser")
    registered = calls.project.call_args.args[1]
    assert registered.is_absolute()
    assert registered == workdir.resolve()


def test_nc_target_opens_a_project_then_serves(cli, tmp_path: Path):
    netcdf = tmp_path / "study.nc"
    netcdf.write_bytes(b"the service that reads this is stubbed out")
    calls = cli(netcdf, "--no-browser")

    assert calls.migrations.called
    assert calls.network.call_args.args[1] == netcdf
    assert not calls.project.called
    assert calls.uvicorn.called


def test_target_of_unusable_kind_is_a_usage_error(cli, tmp_path: Path):
    stray = tmp_path / "notes.txt"
    stray.write_text("hello")
    calls = cli(stray, exit_code=2)
    assert not calls.network.called
    assert not calls.project.called
    assert not calls.uvicorn.called


def test_nonexistent_target_exits_nonzero_without_serving(cli, tmp_path: Path):
    calls = cli(tmp_path / "nope", exit_code=2)
    assert not calls.uvicorn.called


def test_nonexistent_nc_target_reports_the_services_refusal(cli, tmp_path: Path):
    """A missing `.nc` is the service's refusal to relay, not a usage error.

    Uses the real `open_network_file`, whose path validation fires before it
    touches the session, so the stubbed session stays untouched.
    """
    with patch(
        "pypsa_app.backend.services.projects.local.open_network_file",
        real_open_network_file,
    ):
        calls = cli(tmp_path / "gone.nc", exit_code=1)
    assert "not found" in calls.result.output.lower()
    assert not calls.uvicorn.called


def test_target_in_server_mode_is_a_usage_error(cli, tmp_path: Path):
    os.environ.update(MODE="server", **BUCKET_ENV)
    workdir = tmp_path / "study"
    mark_checkout(workdir)
    calls = cli(workdir, exit_code=2)
    assert not calls.project.called
    assert not calls.migrations.called
    assert not calls.uvicorn.called


@pytest.fixture
def dotenv_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A cwd whose `.env` sets MODE=server, read the way the app reads it."""
    monkeypatch.setitem(Settings.model_config, "env_file", ".env")
    with CliRunner().isolated_filesystem(temp_dir=tmp_path) as cwd:
        Path(cwd, ".env").write_text(
            "MODE=server\n" + "".join(f"{k}={v}\n" for k, v in BUCKET_ENV.items())
        )
        yield Path(cwd)


def test_mode_from_dotenv_binds_all_interfaces_and_opens_no_browser(cli, dotenv_server):
    calls = cli()
    assert calls.uvicorn.call_args.kwargs["host"] == "0.0.0.0"
    assert not calls.thread.called


def test_target_with_mode_from_dotenv_is_a_usage_error(
    cli, dotenv_server, tmp_path: Path
):
    workdir = tmp_path / "study"
    mark_checkout(workdir)
    calls = cli(workdir, exit_code=2)
    assert not calls.project.called
    assert not calls.migrations.called
    assert not calls.uvicorn.called


def test_invalid_setting_fails_before_serving(cli):
    os.environ["WORKER_KINDS"] = "bogus"
    calls = cli("--no-browser", exit_code=1)
    assert "WORKER_KINDS" in calls.result.output
    assert not calls.uvicorn.called


def test_project_registration_error_reports_and_does_not_serve(cli, tmp_path: Path):
    workdir = tmp_path / "study"
    workdir.mkdir()

    def boom(*_args, **_kwargs):
        raise UnprocessableError(f"not a git repository: {workdir}")

    with patch("pypsa_app.backend.services.projects.local.register_project_dir", boom):
        calls = cli(workdir, exit_code=1)
    assert "not a git repository" in calls.result.output
    assert not calls.uvicorn.called


# --- manage ---------------------------------------------------------------


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    """An isolated sqlite database the CLI's own migration step creates."""
    url = f"sqlite:///{tmp_path}/pypsa-app.db"
    settings_override(mode="server", database_url=url, data_dir=str(tmp_path))
    return url


def _invoke(*args: str):
    return CliRunner().invoke(main, ["manage", *args])


def test_manage_without_subcommand_lists_settings_not_password_commands():
    result = CliRunner().invoke(main, ["manage"])

    assert "settings" in result.output
    assert "enable-password-login" not in result.output
    assert "disable-password-login" not in result.output


def test_manage_migrates_then_verifies(cli, db_url: str):
    order = _migrate_verify_order(cli.calls)

    cli("manage", "settings", "list")

    assert [name for name, *_ in order.mock_calls] == ["migrate", "verify"]


def test_manage_creates_a_missing_data_dir(tmp_path: Path) -> None:
    data_dir = tmp_path / "missing" / "data"
    settings_override(
        mode="server",
        database_url=f"sqlite:///{tmp_path}/pypsa-app.db",
        data_dir=str(data_dir),
    )

    result = _invoke("settings", "list")

    assert result.exit_code == 0, result.output or result.exception
    assert data_dir.is_dir()


def test_settings_set_then_get_shows_override_then_unset_restores_default(
    db_url: str,
) -> None:
    result = _invoke("settings", "set", "session_ttl", "7200")
    assert result.exit_code == 0, result.output
    assert "7200" in result.output

    got = _invoke("settings", "get", "session_ttl")
    assert got.exit_code == 0, got.output
    assert "source: override" in got.output
    assert "class: live" in got.output
    assert "value: 7200" in got.output

    assert _invoke("settings", "unset", "session_ttl").exit_code == 0
    assert "source: default" in _invoke("settings", "get", "session_ttl").output


def test_settings_unset_drops_a_stale_retired_row(db_url: str) -> None:
    from sqlalchemy import create_engine, text

    assert _invoke("settings", "list").exit_code == 0  # migrates the database
    engine = create_engine(db_url)
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO runtime_settings (key, value) VALUES (:k, :v)"),
            {"k": "store_upstream", "v": '"https://old.example.org"'},
        )

    result = _invoke("settings", "unset", "store_upstream")

    assert result.exit_code == 0, result.output or result.exception
    assert "store_upstream: unset" in result.output
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM runtime_settings")).scalar() == 0
    engine.dispose()
    assert _invoke("settings", "set", "store_upstream", "x").exit_code != 0


def test_settings_list_has_one_line_per_field(db_url: str) -> None:
    result = _invoke("settings", "list")

    assert result.exit_code == 0, result.output
    lines = [line for line in result.output.splitlines() if line.startswith("mode ")]
    assert len(lines) == 1
    assert "boot" in lines[0]


def test_settings_list_marks_pinned_fields(db_url: str) -> None:
    settings_override(session_ttl=100)

    result = _invoke("settings", "list")

    line = next(
        ln for ln in result.output.splitlines() if ln.startswith("session_ttl ")
    )
    assert "(pinned by the environment)" in line


def test_settings_set_on_a_pinned_field_is_refused(db_url: str) -> None:
    settings_override(session_ttl=100)

    result = _invoke("settings", "set", "session_ttl", "50")

    assert result.exit_code == 1
    assert "session_ttl: pinned by the environment (SESSION_TTL)" in result.output


def test_settings_set_on_a_boot_field_is_refused(db_url: str) -> None:
    result = _invoke("settings", "set", "mode", "local")

    assert result.exit_code == 1
    assert "mode: " in result.output


def test_settings_set_on_a_restart_field_says_so(db_url: str) -> None:
    result = _invoke("settings", "set", "cors_origins", "http://x")

    assert result.exit_code == 0, result.output
    assert "applies after a restart" in result.output


def test_settings_set_parses_json_for_non_text_fields(db_url: str) -> None:
    result = _invoke("settings", "set", "oidc_only", "false")

    assert result.exit_code == 0, result.output


def test_settings_set_keeps_text_fields_as_is(db_url: str) -> None:
    result = _invoke("settings", "set", "agent_llm_base_url", "123")

    assert result.exit_code == 0, result.output
    assert "123" in _invoke("settings", "get", "agent_llm_base_url").output


def test_settings_set_and_get_mask_a_secret(db_url: str) -> None:
    result = _invoke("settings", "set", "agent_llm_api_key", "sk-very-secret")

    assert result.exit_code == 0, result.output
    assert "sk-very-secret" not in result.output
    got = _invoke("settings", "get", "agent_llm_api_key")
    assert "sk-very-secret" not in got.output
    assert "value: '***'" in got.output
    assert "sk-very-secret" not in _invoke("settings", "list").output


def test_settings_list_masks_the_password_in_a_url(tmp_path: Path) -> None:
    settings_override(
        mode="server",
        database_url=f"sqlite:///{tmp_path}/pypsa-app.db",
        data_dir=str(tmp_path),
        redis_url="redis://user:hunter2@localhost:6379/0",
    )

    result = _invoke("settings", "list")

    assert result.exit_code == 0, result.output
    assert "hunter2" not in result.output
    assert "user:***@localhost" in result.output


# --- fail-fast on an occupied port ----------------------------------------


def test_occupied_port_exits_nonzero(tmp_path: Path):
    """No guard of our own, uvicorn's bind failure must end the process."""
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        port = occupied.getsockname()[1]

        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pypsa_app.cli",
                "--no-browser",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            env={**os.environ, "MODE": "local", "DATA_DIR": str(tmp_path / "data")},
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )

    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert "address already in use" in (proc.stdout + proc.stderr).lower()
