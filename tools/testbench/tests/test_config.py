"""Tests for BenchConfig - env-var loading and auth-credential validation."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

import testbench
from testbench import launch
from testbench.config import BenchConfig


def _clear_eval_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("TESTBENCH_"):
            monkeypatch.delenv(key, raising=False)


def test_defaults_load_with_empty_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_eval_env(monkeypatch)
    config = BenchConfig()
    assert config.app_url == "http://localhost:8000"
    assert config.app_user is None
    assert config.workflow_url == "https://github.com/PyPSA/pypsa-eur"
    assert config.sim_model == "claude-sonnet-4-5"
    assert (
        config.results_dir == Path(testbench.__file__).resolve().parents[1] / "results"
    )
    assert config.max_turns == 22
    assert config.max_oracle == 2
    assert config.token_cap == 8_000_000
    assert config.auth_enabled is False
    assert config.data_dir == Path.home() / ".testbench"
    assert config.host == "127.0.0.1"
    assert config.port == 4318
    assert config.app_command == "uv run pypsa-app"
    assert config.db_path == config.data_dir / "spans.sqlite"
    assert config.endpoint == "http://127.0.0.1:4318"


def test_app_user_without_password_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_eval_env(monkeypatch)
    monkeypatch.setenv("TESTBENCH_APP_USER", "alice")
    with pytest.raises(ValidationError):
        BenchConfig()


def test_all_three_credentials_enable_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_eval_env(monkeypatch)
    monkeypatch.setenv("TESTBENCH_APP_USER", "alice")
    monkeypatch.setenv("TESTBENCH_APP_EMAIL", "alice@example.com")
    monkeypatch.setenv("TESTBENCH_APP_PASSWORD", "secret")
    config = BenchConfig()
    assert config.auth_enabled is True


def test_results_dir_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_eval_env(monkeypatch)
    monkeypatch.setenv("TESTBENCH_RESULTS_DIR", "/tmp/eval-results")
    config = BenchConfig()
    assert config.results_dir == Path("/tmp/eval-results")


def test_serve_binds_the_configured_host_and_trusts_forwarded_ips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(launch.uvicorn, "run", lambda _app, **kw: calls.append(kw))
    monkeypatch.setenv("TESTBENCH_HOST", "0.0.0.0")
    monkeypatch.setenv("TESTBENCH_FORWARDED_ALLOW_IPS", "10.0.0.1,10.0.0.2")

    launch.serve(BenchConfig())

    assert calls == [
        {
            "host": "0.0.0.0",
            "port": 4318,
            "proxy_headers": True,
            "forwarded_allow_ips": "10.0.0.1,10.0.0.2",
        }
    ]


def test_pr_ready_treats_empty_token_as_unset() -> None:
    assert not BenchConfig(repo_url="u", repo_token=SecretStr("")).pr_ready
    assert BenchConfig(repo_url="u", repo_token=SecretStr("t")).pr_ready
