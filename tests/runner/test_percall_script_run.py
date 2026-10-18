"""stream_script: the generic VM-run script-running seam,
seamed through LocalExecutor and a real python3 (mirrors
tests/runner/test_percall_executor.py's seam). run_cells' own behavioral
suite lives in tests/runner/test_percall_cell_run.py."""

import sys
from pathlib import Path
from typing import Any

from runner.percall.executor import ExecResult, LocalExecutor, workdir_lock
from runner.percall.models import ExecConfig, ExecProject
from runner.percall.policy import MountPolicy
from runner.percall.script_run import stream_script


def _exec_config(**overrides: Any) -> ExecConfig:
    values: dict[str, Any] = {
        "python": sys.executable,
        "timeout": 10,
        "output_cap": 65536,
        "default_repo_url": "http://repo",
        "dryrun_timeout": 300,
        "report_run_timeout": 600,
    }
    values.update(overrides)
    return ExecConfig(**values)


def _project(workdir: Path) -> ExecProject:
    return ExecProject(project_id="p1", workdir=str(workdir))


async def test_stream_script_yields_lines_reading_input_then_terminal_ok(
    tmp_path: Path,
) -> None:
    script = (
        "import sys\n"
        "text = open(sys.argv[1], encoding='utf-8').read()\n"
        "print(f'got: {text}')\n"
        "print('done')\n"
    )

    items: list[str | ExecResult] = [
        item
        async for item in stream_script(
            LocalExecutor(),
            script=script,
            input_text="hello",
            exec_config=_exec_config(),
            project=_project(tmp_path),
            timeout=10,
            policy=MountPolicy(),
        )
    ]

    assert items[:-1] == ["got: hello", "done"]
    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.exit_code == 0
    assert not result.timed_out
    assert list(tmp_path.iterdir()) == []


async def test_stream_script_early_close_still_unlinks_temp_files(
    tmp_path: Path,
) -> None:
    script = "import sys, time\nprint('line1')\nsys.stdout.flush()\ntime.sleep(30)\n"

    gen = stream_script(
        LocalExecutor(),
        script=script,
        input_text="unused",
        exec_config=_exec_config(),
        project=_project(tmp_path),
        timeout=10,
        policy=MountPolicy(),
    )
    first = await anext(gen)
    assert first == "line1"
    await gen.aclose()

    assert list(tmp_path.iterdir()) == []
    # The inner executor.stream() generator holds the workdir lock for its
    # whole life; if stream_script dropped the explicit aclose() and left it
    # to garbage collection instead, this would still be held (or wedged)
    # here, deadlocking every later call against the same workdir.
    assert not workdir_lock(tmp_path.resolve()).locked()


class _StageRecordingExecutor:
    """Records what run/stream were handed and writes nothing anywhere."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def run(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 matches the Executor protocol
        output_cap: int,
        *,
        job: str = "tool",
        stage: dict[str, str] | None = None,
        policy: MountPolicy = MountPolicy(),
    ) -> ExecResult:
        self.calls.append(
            {
                "argv": argv,
                "cwd": cwd,
                "stage": dict(stage or {}),
                "workdir_readonly": policy.workdir_readonly,
                "writable_paths": list(policy.writable_paths),
            }
        )
        return ExecResult(
            stdout="", stderr="", exit_code=0, truncated=False, timed_out=False
        )

    async def stream(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 matches the Executor protocol
        output_cap: int,
        *,
        job: str = "tool",
        stage: dict[str, str] | None = None,
        policy: MountPolicy = MountPolicy(),
    ) -> Any:
        self.calls.append(
            {
                "argv": argv,
                "cwd": cwd,
                "stage": dict(stage or {}),
                "workdir_readonly": policy.workdir_readonly,
                "writable_paths": list(policy.writable_paths),
            }
        )
        yield ExecResult(
            stdout="", stderr="", exit_code=0, truncated=False, timed_out=False
        )


async def test_stream_script_stages_script_and_input_and_writes_nothing_itself(
    tmp_path: Path,
) -> None:
    recorder = _StageRecordingExecutor()
    script = "import sys\nprint(open(sys.argv[1]).read())\n"

    items = [
        item
        async for item in stream_script(
            recorder,
            script=script,
            input_text='{"cells": []}',
            exec_config=_exec_config(),
            project=_project(tmp_path),
            timeout=10,
            policy=MountPolicy(),
        )
    ]

    assert isinstance(items[-1], ExecResult)
    [call] = recorder.calls
    staged = call["stage"]
    assert sorted(v for v in staged.values()) == sorted([script, '{"cells": []}'])
    assert all(rel.startswith(".pypsa-app/") for rel in staged)
    script_rel = next(rel for rel, v in staged.items() if v == script)
    input_rel = next(rel for rel, v in staged.items() if v == '{"cells": []}')
    assert call["argv"][1] == str(tmp_path / script_rel)
    assert call["argv"][2] == str(tmp_path / input_rel)
    assert list(tmp_path.rglob("*")) == []


async def test_stream_script_passes_workdir_readonly_to_the_executor(
    tmp_path: Path,
) -> None:
    recorder = _StageRecordingExecutor()

    _ = [
        item
        async for item in stream_script(
            recorder,
            script="pass\n",
            input_text="{}",
            exec_config=_exec_config(),
            project=_project(tmp_path),
            timeout=10,
            policy=MountPolicy(workdir_readonly=True),
        )
    ]

    assert recorder.calls[0]["workdir_readonly"] is True
