import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from testbench.cli import _build_parser
from testbench.config import BenchConfig
from testbench.evals.report import BatchManifest
from testbench.scheduler import (
    Target,
    batch_id,
    build_argv,
    is_due,
    pr_env,
    target_of,
    trials_for,
    unchanged,
)
from testbench.triggers import Settings, Trigger


def at(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def trigger(**kw: object) -> Trigger:
    base = {
        "id": 3,
        "name": "regression nightly",
        "kind": "schedule",
        "schedule": "0 2 * * *",
        "tier": "regression",
        "trials": None,
        "until": "bundle",
        "reuse": True,
        "enabled": True,
        "created_at": "2026-03-01T00:00:00+00:00",
        "updated_at": "2026-03-01T00:00:00+00:00",
    }
    return Trigger(**{**base, **kw})  # type: ignore[arg-type]


def config() -> BenchConfig:
    return BenchConfig(
        app_url="http://dev:8000",
        data_dir=Path("/data"),
        sim_model="sim-1",
        judge_model=None,
        assistant_model=None,
    )


def test_nightly_that_ran_yesterday_is_due_after_two() -> None:
    last = at(2026, 3, 4, 2, 0)
    t = trigger()
    assert not is_due(t, last, at(2026, 3, 5, 1, 59))
    assert is_due(t, last, at(2026, 3, 5, 2, 0))
    assert is_due(t, last, at(2026, 3, 5, 9, 0))


def test_never_ran_is_not_due_for_slots_before_updated_at() -> None:
    t = trigger(updated_at="2026-03-05T05:00:00+00:00")
    assert not is_due(t, None, at(2026, 3, 5, 6, 0))
    assert is_due(t, None, at(2026, 3, 6, 2, 0))


def test_an_older_last_start_does_not_back_fire_before_updated_at() -> None:
    t = trigger(updated_at="2026-03-05T05:00:00+00:00")
    assert not is_due(t, at(2026, 3, 1, 2, 0), at(2026, 3, 5, 6, 0))


def test_a_recent_skipped_row_counts_as_last_start() -> None:
    t = trigger()
    assert not is_due(t, at(2026, 3, 5, 2, 0), at(2026, 3, 5, 12, 0))


def test_disabled_and_cronless_triggers_are_never_due() -> None:
    assert not is_due(trigger(enabled=False), None, at(2030, 1, 1))
    assert not is_due(
        trigger(kind="pr", pr_number=1, schedule=None), None, at(2030, 1, 1)
    )


def test_naive_stored_timestamps_are_read_as_utc() -> None:
    t = trigger(updated_at="2026-03-05T05:00:00")
    assert is_due(t, None, at(2026, 3, 6, 2, 0))


def pins_target() -> Target:
    return Target(app_commit="abc", assistant_model="a", sim_model="s", judge_model="j")


def manifest(**kw: object) -> BatchManifest:
    base = {
        "batch": "b",
        "started_at": at(2026, 3, 1),
        "app_commit": "abc",
        "assistant_model": "a",
        "sim_model": "s",
        "judge_model": "j",
    }
    return BatchManifest(**{**base, **kw})  # type: ignore[arg-type]


def test_unchanged_needs_all_four_fields_equal() -> None:
    assert unchanged(pins_target(), manifest())
    for field in ("app_commit", "assistant_model", "sim_model", "judge_model"):
        assert not unchanged(pins_target(), manifest(**{field: "other"}))


def test_unchanged_is_false_without_last_or_with_a_missing_field() -> None:
    assert not unchanged(pins_target(), None)
    target = pins_target().model_copy(update={"app_commit": None})
    assert not unchanged(target, manifest(app_commit=None))


def test_target_of_follows_pin_precedence() -> None:
    version = {"version": "1.2.3+gdeadbee", "agent_models": ["m1", "m2"]}
    t = target_of(version, config())
    assert t == Target(
        app_commit="deadbee",
        assistant_model="m1",
        sim_model="sim-1",
        judge_model="sim-1",
    )
    cfg = config().model_copy(update={"assistant_model": "m2", "judge_model": "jj"})
    t = target_of(version, cfg)
    assert (t.assistant_model, t.judge_model) == ("m2", "jj")
    empty = target_of({}, config())
    assert empty.app_commit is None
    assert empty.assistant_model is None


def test_target_of_resolves_sim_and_judge_like_the_driver() -> None:
    cfg = BenchConfig(assistant_base_url="http://llm/v1", assistant_models="gpt-x")
    t = target_of({}, cfg)
    assert (t.sim_model, t.judge_model) == ("gpt-x", "gpt-x")


def test_batch_id_format() -> None:
    assert batch_id(trigger(), at(2026, 3, 5, 2, 0, 7)) == "t3-20260305T020007Z"


def test_trials_for_null_uses_k_else_one() -> None:
    assert trials_for(trigger(), Settings(k=3)) == 3
    assert trials_for(trigger(), Settings()) == 1
    assert trials_for(trigger(trials=2), Settings(k=3)) == 2


def seeds() -> list[Trigger]:
    return [
        trigger(),
        trigger(
            id=4,
            name="capability weekly",
            schedule="0 3 * * 0",
            tier="capability",
            trials=1,
        ),
    ]


def test_argv_for_the_regression_seed() -> None:
    argv = build_argv(trigger(), "t3-x", config(), Settings(k=3), python="py")
    assert argv == [
        "py", "-m", "testbench.cli", "evals", "run",
        "--base-url", "http://dev:8000", "--batch", "t3-x",
        "--results", str(Path("/data/results")),
        "--trials", "3", "--until", "bundle",
        "--tier", "regression", "--reuse",
    ]  # fmt: skip


def test_argv_for_the_capability_seed_and_optional_flags() -> None:
    t = seeds()[1]
    argv = build_argv(t, "b", config(), Settings(k=3), python="py")
    assert argv[argv.index("--trials") + 1] == "1"
    assert argv[argv.index("--tier") + 1] == "capability"
    full = trigger(kinds="app,study", only_names="a,b", token_cap=100, eur_cap=2.5,
                   aa=True, reuse=False)  # fmt: skip
    argv = build_argv(full, "b", config(), Settings(), python="py")
    assert argv[argv.index("--kind") + 1] == "app,study"
    assert argv[argv.index("--only") + 1] == "a,b"
    assert argv[argv.index("--token-cap") + 1] == "100"
    assert argv[argv.index("--eur-cap") + 1] == "2.5"
    assert "--aa" in argv
    assert "--reuse" not in argv


def test_default_python_is_the_running_interpreter() -> None:
    assert build_argv(trigger(), "b", config(), Settings())[0] == sys.executable


@pytest.mark.parametrize("which", [0, 1])
def test_argv_parses_through_the_real_evals_run_parser(which: int) -> None:
    extra = trigger(kinds="app", only_names="x", token_cap=5, eur_cap=1.5, aa=True)
    for trig in (seeds()[which], extra):
        argv = build_argv(trig, "b1", config(), Settings(k=2), python="py")
        args = _build_parser().parse_args(argv[3:])
        assert isinstance(args, argparse.Namespace)
        assert (args.command, args.batch, args.base_url) == (
            "evals",
            "b1",
            "http://dev:8000",
        )
        assert args.trials == trials_for(trig, Settings(k=2))
        assert args.results == Path("/data/results")
        assert args.reuse is trig.reuse
        assert args.aa is trig.aa
        assert args.token_cap == trig.token_cap
        assert args.eur_cap == trig.eur_cap
        assert args.tier == trig.tier
        assert args.until == trig.until


def test_pr_env_fills_the_assistant_from_the_sim_provider(tmp_path: Path) -> None:
    cfg = BenchConfig(
        sim_api_key="simkey",
        sim_base_url="http://sim/v1",
        sim_model="sim-1",
        assistant_from_data_dir=tmp_path,
    )
    env = pr_env(cfg, tmp_path / "wt")
    assert env["TESTBENCH_ASSISTANT_BASE_URL"] == "http://sim/v1"
    assert env["TESTBENCH_ASSISTANT_API_KEY"] == "simkey"
    assert env["TESTBENCH_ASSISTANT_MODELS"] == "sim-1"


def test_pr_env_keeps_a_configured_assistant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assistant = {
        "TESTBENCH_ASSISTANT_BASE_URL": "http://assistant/v1",
        "TESTBENCH_ASSISTANT_API_KEY": "akey",
        "TESTBENCH_ASSISTANT_MODELS": "a-1,a-2",
    }
    for key, value in assistant.items():
        monkeypatch.setenv(key, value)
    cfg = BenchConfig(
        sim_api_key="simkey",
        sim_base_url="http://sim/v1",
        assistant_from_data_dir=tmp_path,
    )
    env = pr_env(cfg, tmp_path / "wt")
    assert {k: env[k] for k in assistant} == assistant
