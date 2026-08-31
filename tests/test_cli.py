"""Tests for the pypsa-app CLI."""

import os
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from pypsa_app.backend.settings import SERVER_ONLY_FIELDS, Settings
from pypsa_app.cli import main


@pytest.fixture(autouse=True)
def _isolate_env():
    """Fully restore os.environ, since serve writes to it directly."""
    saved = dict(os.environ)
    for key in ("MODE", "DATA_DIR", *(f.upper() for f in SERVER_ONLY_FIELDS)):
        os.environ.pop(key, None)
    yield
    os.environ.clear()
    os.environ.update(saved)


def _run(args):
    with patch("pypsa_app.cli.uvicorn.run") as run:
        result = CliRunner().invoke(main, ["serve", *args])
    assert result.exit_code == 0, result.output
    return run


def test_serve_no_flags_binds_loopback():
    run = _run([])
    assert run.call_args.kwargs["host"] == "127.0.0.1"


def test_serve_server_mode_binds_all_interfaces():
    os.environ["MODE"] = "server"
    run = _run([])
    assert run.call_args.kwargs["host"] == "0.0.0.0"


def test_serve_explicit_host_wins_over_server_mode():
    os.environ["MODE"] = "server"
    run = _run(["--host", "192.0.2.10"])
    assert run.call_args.kwargs["host"] == "192.0.2.10"


def test_serve_explicit_host_wins_in_local():
    run = _run(["--host", "192.0.2.10"])
    assert run.call_args.kwargs["host"] == "192.0.2.10"


def test_serve_sets_no_server_only_env_vars_in_local(tmp_path: Path):
    """serve must not export a var that MODE=local's Settings() would reject.

    BASE_URL used to be pinned here for the agent back-channel/cookies, but
    both only exist in server mode, so local serve has no reason to touch any
    server-only setting: it should leave the local env surface at MODE (unset,
    defaulting to local) and DATA_DIR only.
    """
    _run(["--port", "9000", "--data-dir", str(tmp_path)])
    leaked = SERVER_ONLY_FIELDS & {k.lower() for k in os.environ}
    assert not leaked

    # The documented startup path must actually construct without raising.
    Settings()


def test_serve_data_dir_flag_sets_data_dir_env(tmp_path: Path):
    _run(["--data-dir", str(tmp_path)])
    assert os.environ["DATA_DIR"] == str(tmp_path)
