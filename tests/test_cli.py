"""Tests for the pypsa-app CLI."""

import os
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from pypsa_app.cli import main


@pytest.fixture(autouse=True)
def _isolate_env():
    """Fully restore os.environ, since serve writes to it directly."""
    saved = dict(os.environ)
    for key in ("MODE", "BASE_URL"):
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


def test_serve_injects_base_url_in_local():
    _run(["--port", "9000"])
    assert os.environ["BASE_URL"] == "http://127.0.0.1:9000"


def test_serve_no_base_url_in_server_mode():
    os.environ["MODE"] = "server"
    _run([])
    assert "BASE_URL" not in os.environ
