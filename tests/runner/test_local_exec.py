"""`LocalExec` over real subprocesses: env filtering, budgets, duration cap, workdir."""

from __future__ import annotations

from pathlib import Path

import pytest

from runner.calls.budget import TurnBudget
from runner.calls.call import Call, collect
from runner.calls.policy import MountPolicy
from runner.errors import ExecBudgetError, WorkdirReadonlyError
from runner.local import DENIED_SUFFIXES, LocalExec, subprocess_env
from tests.support.waiting import async_wait_for

JOB_ID = "job-1"
PARENT = {
    "PATH": "/usr/bin:/bin",
    "HOME": "/home/someone",
    "HTTPS_PROXY": "http://proxy:3128",
    "GRB_LICENSE_FILE": "/lic/gurobi.lic",
    "FOO_KEY": "k",
    "X_SECRET": "s",
    "GH_TOKEN": "t",
    "DB_PASSWORD": "p",
    "DATA_DIR": "/data",
    "lower_key": "k",
    "data_dir": "/data",
}
BUDGET = TurnBudget(calls_per_turn=2, call_seconds=1, turn_seconds=60, output_cap=64)


def _seam(budget: TurnBudget = BUDGET) -> LocalExec:
    return LocalExec(env=subprocess_env(PARENT, ["DATA_DIR"]), budget=budget)


def _call(argv: list[str], cwd: Path, **kw: object) -> Call:
    return Call(argv=argv, cwd=cwd, timeout=30, output_cap=10_000, **kw)  # type: ignore[arg-type]


def _assert_filtered(lines: dict[str, str]) -> None:
    for gone in (
        "FOO_KEY",
        "X_SECRET",
        "GH_TOKEN",
        "DB_PASSWORD",
        "DATA_DIR",
        "lower_key",
        "data_dir",
    ):
        assert gone not in lines
    assert lines["PATH"] == PARENT["PATH"]
    assert lines["HOME"] == PARENT["HOME"]
    assert lines["HTTPS_PROXY"] == PARENT["HTTPS_PROXY"]
    assert lines["GRB_LICENSE_FILE"] == PARENT["GRB_LICENSE_FILE"]


def _parse_env(text: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def test_denied_names_and_suffixes_ignore_case() -> None:
    assert DENIED_SUFFIXES == ("_KEY", "_SECRET", "_TOKEN", "_PASSWORD")
    env = subprocess_env(PARENT, ["DATA_DIR"])
    assert "lower_key" not in env
    assert "data_dir" not in env
    assert "DATA_DIR" not in env
    assert "FOO_KEY" not in env


def test_env_is_a_read_only_copy() -> None:
    seam = _seam()
    with pytest.raises(TypeError):
        seam.env["NEW"] = "x"  # type: ignore[index]
    assert seam.confinement == "none"


def test_surface_is_cached_and_budgeted() -> None:
    seam = _seam()
    assert seam.surface() is seam.surface()
    assert seam.surface().turn_budget is BUDGET


class TestToolCall:
    async def test_env_is_filtered(self, tmp_path: Path) -> None:
        # Absolute env so the PATH under test is the seam's own.
        seam = LocalExec(
            env={**subprocess_env(PARENT, ["DATA_DIR"])},
            budget=TurnBudget(10, 10, 60, 100_000),
        )
        result = await collect(
            seam.surface().for_turn().executor, _call(["/usr/bin/env"], tmp_path)
        )
        _assert_filtered(_parse_env(result.stdout))

    async def test_runs_in_cwd(self, tmp_path: Path) -> None:
        result = await collect(
            _seam().surface().for_turn().executor, _call(["/bin/pwd"], tmp_path)
        )
        assert Path(result.stdout.strip()).resolve() == tmp_path.resolve()

    async def test_call_seconds_times_out(self, tmp_path: Path) -> None:
        result = await collect(
            _seam().surface().for_turn().executor,
            _call(["/bin/sleep", "30"], tmp_path),
        )
        assert result.timed_out is True

    async def test_third_call_is_refused(self, tmp_path: Path) -> None:
        executor = _seam().surface().for_turn().executor
        for _ in range(2):
            await collect(executor, _call(["/usr/bin/true"], tmp_path))
        with pytest.raises(ExecBudgetError):
            await collect(executor, _call(["/usr/bin/true"], tmp_path))

    async def test_output_is_clamped(self, tmp_path: Path) -> None:
        result = await collect(
            _seam().surface().for_turn().executor,
            _call(["/usr/bin/env"], tmp_path),
        )
        # The cap is on whole lines: the line that crosses it is the last one kept.
        assert "HTTPS_PROXY" in result.stdout
        assert "GRB_LICENSE_FILE" not in result.stdout

    async def test_live_run_workdir_is_refused(self, tmp_path: Path) -> None:
        call = _call(
            ["/usr/bin/true"], tmp_path, policy=MountPolicy(workdir_readonly=True)
        )
        with pytest.raises(WorkdirReadonlyError):
            await collect(_seam().surface().for_turn().executor, call)


class TestRun:
    async def test_run_env_is_filtered(self, tmp_path: Path) -> None:
        out = tmp_path / "env.out"
        script = tmp_path / "run.sh"
        script.write_text(
            f'#!/bin/bash\n/usr/bin/env > "{out}.tmp"\nmv "{out}.tmp" "{out}"\n'
        )
        script.chmod(0o755)
        workdir = tmp_path / "work"
        workdir.mkdir()
        await (
            _seam()
            .transport(10.0)
            .spawn_detached(str(script), job_id=JOB_ID, workdir=str(workdir))
        )
        text = await async_wait_for(
            lambda: (out.exists() and out.read_text()) or None,
            timeout=15.0,
            message="env output never appeared",
        )
        _assert_filtered(_parse_env(text))

    async def test_max_duration_ends_the_run(self, tmp_path: Path) -> None:
        from runner import control

        workdir = tmp_path / "work"
        workdir.mkdir()
        pid_path = Path(control.control_dir(str(workdir), JOB_ID)) / control.PID_FILE
        pid_path.parent.mkdir(parents=True)
        script = tmp_path / "run.sh"
        script.write_text(f'#!/bin/bash\necho $$ > "{pid_path}"\nsleep 60\n')
        script.chmod(0o755)
        transport = _seam().transport(10.0)
        await transport.spawn_detached(
            str(script), job_id=JOB_ID, workdir=str(workdir), max_duration=1
        )

        async def dead() -> bool | None:
            return (not await transport.is_alive(JOB_ID, str(workdir))) or None

        await async_wait_for(dead, timeout=15.0, message="run outlived max_duration")
