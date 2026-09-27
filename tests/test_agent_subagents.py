"""Tests for the subagent config vocabulary, grants, deps, envelope,
registry, and prompt rendering.

Direct module-level unit tests, the same seam `tests/test_agent_registry.py`
uses for its registry. No I/O, no app machinery, just the pure dataclasses
and the in-memory config registry.
"""

import httpx
import pytest

from agent.deps import TurnDeps
from agent.schemas import ExecConfig, KnowledgeConfig, ProjectDirInfo
from agent.subagents import (
    DEFAULT_REQUEST_LIMIT,
    DEPTH_CAP,
    ArtifactsGrant,
    DispatchGrant,
    FiguresGrant,
    KnowledgeGrant,
    ShellGrant,
    SubagentConfig,
    WorkdirReadGrant,
    WorkdirWriteGrant,
    get_config,
    grant_satisfied,
    register,
    registered,
    render_prompt,
    unregister,
)
from tests.helpers.subagents import FixtureInput, fixture_config, registered_fixture

__all__ = ["registered_fixture"]


# --- registry -------------------------------------------------------------


def test_register_then_get_returns_the_config() -> None:
    config = fixture_config(name="scout-a")
    register(config)
    try:
        assert get_config("scout-a") is config
    finally:
        unregister("scout-a")


def test_get_config_unknown_name_is_none() -> None:
    assert get_config("does-not-exist") is None


def test_register_duplicate_name_raises_value_error() -> None:
    config = fixture_config(name="scout-b")
    register(config)
    try:
        with pytest.raises(ValueError, match="scout-b"):
            register(fixture_config(name="scout-b"))
    finally:
        unregister("scout-b")


def test_unregister_removes_the_config() -> None:
    config = fixture_config(name="scout-c")
    register(config)
    unregister("scout-c")
    assert get_config("scout-c") is None


def test_unregister_unknown_name_is_a_no_op() -> None:
    unregister("never-registered")


def test_registered_lists_every_registered_config(
    registered_fixture: SubagentConfig[FixtureInput],
) -> None:
    assert registered_fixture in registered()


def test_register_is_all_or_nothing_when_a_dispatcher_tool_build_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both `Tool` objects must build before anything is mutated, so a
    failure on either one leaves the registry and both toolsets untouched
    instead of half-registered."""
    import agent.subagents as subagents_module

    config = fixture_config(name="scout-atomic")
    original = subagents_module.dispatcher_tool
    calls = 0

    def flaky(cfg: SubagentConfig[FixtureInput], to_turn_deps: object) -> object:
        nonlocal calls
        calls += 1
        if calls == 2:
            msg = "boom"
            raise RuntimeError(msg)
        return original(cfg, to_turn_deps)

    monkeypatch.setattr(subagents_module, "dispatcher_tool", flaky)

    with pytest.raises(RuntimeError, match="boom"):
        register(config)

    assert get_config("scout-atomic") is None
    assert "scout-atomic" not in subagents_module._dispatch_functions.tools
    assert "scout-atomic" not in subagents_module._subagent_dispatch_functions.tools


# --- render_prompt ----------------------------------------------------------


def test_render_prompt_renders_two_fields_as_two_lines() -> None:
    state = FixtureInput(question="What is the peak load?", detail="in 2030")

    assert render_prompt(state) == ("question: What is the peak load?\ndetail: in 2030")


def test_render_prompt_omits_unset_fields() -> None:
    state = FixtureInput(question="What is the peak load?")

    assert render_prompt(state) == "question: What is the peak load?"


# --- config defaults ---------------------------------------------------------


def test_fixture_config_defaults_to_text_output_is_overridden_by_helper() -> None:
    # The fixture helper sets an explicit output_model, a bare config without
    # one defaults to plain text (None).
    config = fixture_config(output_model=None)
    assert config.output_model is None


def test_config_default_request_limit_is_the_shared_constant() -> None:
    config = fixture_config()
    assert config.request_limit == DEFAULT_REQUEST_LIMIT


def test_config_default_gate_is_always_visible() -> None:
    config = fixture_config()
    assert config.gate(object()) is True


def test_depth_cap_is_two() -> None:
    assert DEPTH_CAP == 2


# --- workdir grant prefix validation ------------------------------------------


@pytest.mark.parametrize("bad_prefix", ["", "/"])
def test_workdir_read_grant_rejects_degenerate_prefix(bad_prefix: str) -> None:
    """A prefix that rstrips to empty would deny every path while the
    refusal's `granted: /` reads as full access; reject it at construction."""
    with pytest.raises(ValueError, match="empty"):
        WorkdirReadGrant(prefixes=(bad_prefix,))


@pytest.mark.parametrize("bad_prefix", ["", "/"])
def test_workdir_write_grant_rejects_degenerate_prefix(bad_prefix: str) -> None:
    with pytest.raises(ValueError, match="empty"):
        WorkdirWriteGrant(prefixes=(bad_prefix,))


def test_workdir_read_grant_empty_tuple_is_still_unrestricted() -> None:
    """The empty-tuple sentinel for "all of it" is not itself a degenerate
    prefix, only a non-empty prefix that rstrips to empty is rejected."""
    assert WorkdirReadGrant().prefixes == ()


def test_workdir_write_grant_accepts_a_real_prefix() -> None:
    assert WorkdirWriteGrant(prefixes=("results/",)).prefixes == ("results/",)


# --- grant_satisfied ---------------------------------------------------------

_PROJECT = ProjectDirInfo(project_id="p1", workdir="/fake")
_EXEC = ExecConfig(
    python="python3",
    timeout=30,
    output_cap=4096,
    default_repo_url="http://repo",
    dryrun_timeout=300,
    report_run_timeout=600,
)
_KNOWLEDGE = KnowledgeConfig(root="/fake-knowledge")


def _deps(**overrides: object) -> TurnDeps:
    defaults: dict[str, object] = {
        "app_base_url": "http://app",
        "turn_token": "tok",
        "http": httpx.AsyncClient(),
    }
    defaults.update(overrides)
    return TurnDeps(**defaults)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("grant", "deps_kwargs", "expected"),
    [
        (KnowledgeGrant(), {"knowledge": _KNOWLEDGE}, True),
        (KnowledgeGrant(), {}, False),
        (WorkdirReadGrant(), {"project": _PROJECT}, True),
        (WorkdirReadGrant(), {}, False),
        (WorkdirWriteGrant(), {"project": _PROJECT}, True),
        (WorkdirWriteGrant(), {}, False),
        (ArtifactsGrant(), {"project": _PROJECT}, True),
        (ArtifactsGrant(), {}, False),
        (FiguresGrant(), {"project": _PROJECT}, True),
        (FiguresGrant(), {}, False),
        (ShellGrant(), {"project": _PROJECT, "exec_config": _EXEC}, True),
        (ShellGrant(), {"project": _PROJECT}, False),
        (ShellGrant(), {"exec_config": _EXEC}, False),
        (ShellGrant(), {}, False),
        (DispatchGrant(), {}, True),
        (
            DispatchGrant(),
            {"project": _PROJECT, "exec_config": _EXEC, "knowledge": _KNOWLEDGE},
            True,
        ),
    ],
)
def test_grant_satisfied_matrix(
    grant: object, deps_kwargs: dict[str, object], *, expected: bool
) -> None:
    assert grant_satisfied(grant, _deps(**deps_kwargs)) is expected  # type: ignore[arg-type]
