"""`build_local_exec`: the one `LocalExec` the app builds from its settings."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.agent.loop import turn_deps
from pypsa_app.backend.services.execution.local import build_local_exec
from pypsa_app.backend.settings import Settings, install_overrides
from runner.calls.budget import BudgetedExecutor, TurnBudget
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.calls.runtime import CallSurface
from runner.envstore import DisabledEnvs
from tests.support.agent import EXEC_CONFIG, make_turn

if TYPE_CHECKING:
    import pytest


def test_env_drops_settings_names_and_secret_suffixes() -> None:
    settings = install_overrides(mode="local")
    environ = {
        "AGENT_LLM_API_KEY": "k",
        "DATABASE_URL": "u",
        "DATA_DIR": "d",
        "MODE": "local",
        "MY_KEY": "1",
        "MY_SECRET": "2",
        "MY_TOKEN": "3",
        "MY_PASSWORD": "4",
        "PATH": "/bin",
        "HOME": "/home/x",
        "HTTPS_PROXY": "http://proxy:3128",
    }

    env = build_local_exec(settings, environ).env

    assert dict(env) == {
        "PATH": "/bin",
        "HOME": "/home/x",
        "HTTPS_PROXY": "http://proxy:3128",
    }


def test_env_defaults_to_the_process_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_LLM_API_KEY", "k")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy:3128")

    env = build_local_exec(install_overrides(mode="local")).env

    assert "AGENT_LLM_API_KEY" not in env
    assert env["HTTPS_PROXY"] == "http://proxy:3128"


def test_budget_is_the_local_default() -> None:
    exec_ = build_local_exec(install_overrides(mode="local"), {})

    assert exec_.budget == TurnBudget(60, 600, 1800, 262144)


def test_budget_follows_explicit_overrides() -> None:
    settings = install_overrides(
        mode="local",
        agent_tool_call_budget=3,
        agent_exec_timeout=4,
        agent_turn_timeout=5,
        agent_exec_output_cap=6,
    )

    assert build_local_exec(settings, {}).budget == TurnBudget(3, 4, 5, 6)


def test_local_mode_accepts_run_max_duration() -> None:
    settings = install_overrides(mode="local", run_max_duration=120)

    assert isinstance(settings, Settings)
    assert settings.run_max_duration == 120


def test_turn_deps_wrap_a_budgeted_surface() -> None:
    exec_ = build_local_exec(install_overrides(mode="local"), {})
    turn = make_turn(exec=EXEC_CONFIG)

    deps = turn_deps(turn, exec_.surface())

    assert deps.exec is not None
    assert isinstance(deps.exec.executor, BudgetedExecutor)


def test_turn_deps_keep_an_unbudgeted_executor() -> None:
    executor = LocalExecutor("pixi", WorkdirLocks())
    turn = make_turn(exec=EXEC_CONFIG)

    deps = turn_deps(turn, CallSurface(executor, DisabledEnvs()))

    assert deps.exec is not None
    assert deps.exec.executor is executor
