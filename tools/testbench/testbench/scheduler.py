"""Scheduling decisions as pure functions: due-ness, the unchanged check and the
`evals run` command a trigger starts."""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from testbench.cron import next_fire, parse_cron
from testbench.evals.instance import assistant_settings, sim_config
from testbench.evals.pins import commit_from_version

if TYPE_CHECKING:
    from pathlib import Path

    from testbench.config import BenchConfig
    from testbench.evals.report import BatchManifest
    from testbench.triggers import Settings, Trigger


class Target(BaseModel):
    """What a batch would run against; None for a part the target did not report."""

    app_commit: str | None = None
    assistant_model: str | None = None
    sim_model: str | None = None
    judge_model: str | None = None


def target_of(version: dict[str, Any], config: BenchConfig) -> Target:
    """The pins `resolve_pins` would pick without the flags; the sim model is
    resolved as the driver does."""
    models = version.get("agent_models") or []
    sim = sim_config(config).sim_model
    return Target(
        app_commit=commit_from_version(version.get("version")),
        assistant_model=config.assistant_model or (str(models[0]) if models else None),
        sim_model=sim,
        judge_model=config.judge_model or sim,
    )


def _utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment


def is_due(trigger: Trigger, last_queued: datetime | None, now: datetime) -> bool:
    """An enabled schedule trigger is due once the first slot after its last
    start, or after its last edit if that is later, has passed."""
    if not trigger.enabled or trigger.kind != "schedule" or not trigger.schedule:
        return False
    baseline = _utc(datetime.fromisoformat(trigger.updated_at))
    if last_queued is not None:
        baseline = max(baseline, _utc(last_queued))
    try:
        return next_fire(parse_cron(trigger.schedule), baseline) <= _utc(now)
    except ValueError:
        return False


def unchanged(target: Target, last: BatchManifest | None) -> bool:
    """True when the target matches the last finished batch on all four pins."""
    if last is None:
        return False
    pairs = (
        (target.app_commit, last.app_commit),
        (target.assistant_model, last.assistant_model),
        (target.sim_model, last.sim_model),
        (target.judge_model, last.judge_model),
    )
    return all(now is not None and now == then for now, then in pairs)


def batch_id(trigger: Trigger, now: datetime) -> str:
    return f"t{trigger.id}-{_utc(now):%Y%m%dT%H%M%SZ}"


def trials_for(trigger: Trigger, settings: Settings) -> int:
    """The trigger's trials, else `k` from settings, else 1."""
    return trigger.trials or settings.k or 1


def _run_argv(
    trigger: Trigger,
    batch: str,
    config: BenchConfig,
    settings: Settings,
    python: str,
    target: list[str],
) -> list[str]:
    argv = [
        python,
        "-m",
        "testbench.cli",
        "evals",
        "run",
        *target,
        "--batch",
        batch,
        "--results",
        str(config.data_dir / "results"),
        "--trials",
        str(trials_for(trigger, settings)),
        "--until",
        trigger.until,
    ]
    if trigger.kinds:
        argv += ["--kind", trigger.kinds]
    if trigger.tier:
        argv += ["--tier", trigger.tier]
    if trigger.only_names:
        argv += ["--only", trigger.only_names]
    if trigger.reuse:
        argv.append("--reuse")
    if trigger.token_cap is not None:
        argv += ["--token-cap", str(trigger.token_cap)]
    if trigger.eur_cap is not None:
        argv += ["--eur-cap", str(trigger.eur_cap)]
    if trigger.aa:
        argv.append("--aa")
    return argv


def build_argv(
    trigger: Trigger,
    batch: str,
    config: BenchConfig,
    settings: Settings,
    python: str = sys.executable,
) -> list[str]:
    target = ["--base-url", config.app_url]
    return _run_argv(trigger, batch, config, settings, python, target)


def build_pr_argv(
    trigger: Trigger,
    batch: str,
    config: BenchConfig,
    settings: Settings,
    sha: str,
    python: str = sys.executable,
) -> list[str]:
    """`build_argv` launching its own app pinned at `sha`, without a second console."""
    target = ["--launch", "--no-console", "--app-commit", sha]
    return _run_argv(trigger, batch, config, settings, python, target)


# Console-only secrets that PR code (build scripts, the launched app) never sees.
_CONSOLE_SECRETS = frozenset({"TESTBENCH_REPO_TOKEN"})


def untrusted_env() -> dict[str, str]:
    """The console's env minus its secrets, for processes running PR code."""
    return {k: v for k, v in os.environ.items() if k not in _CONSOLE_SECRETS}


def pr_env(config: BenchConfig, worktree: Path) -> dict[str, str]:
    """Env for a PR batch app launched from `worktree`, tracing to this console."""
    env = {**untrusted_env(), "TESTBENCH_APP_REPO": str(worktree)}
    if assistant_settings(config) is None:
        # No assistant configured: point it at the sim's provider.
        sim = sim_config(config)
        env |= {
            "TESTBENCH_ASSISTANT_BASE_URL": sim.sim_base_url,
            "TESTBENCH_ASSISTANT_API_KEY": sim.sim_api_key or "",
            "TESTBENCH_ASSISTANT_MODELS": sim.sim_model,
        }
    env.update(config.instance_telemetry_env())
    env["OTEL_EXPORTER_OTLP_ENDPOINT"] = f"http://127.0.0.1:{config.port}"
    return env
