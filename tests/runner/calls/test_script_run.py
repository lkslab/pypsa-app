"""`stream_script` through `LocalExecutor` and a real python3."""

import sys
from pathlib import Path

from runner.calls.call import ExecResult
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.calls.policy import MountPolicy
from runner.calls.script_run import stream_script
from tests.support.fakes.executor import RecordingExecutor


async def test_stream_script_yields_lines_then_terminal_ok(
    tmp_path: Path,
) -> None:
    script = "import sys\nprint(f'got: {len(sys.argv)}')\nprint('done')\n"

    items: list[str | ExecResult] = [
        item
        async for item in stream_script(
            LocalExecutor("pixi", WorkdirLocks()),
            script=script,
            python=sys.executable,
            workdir=str(tmp_path),
            timeout=10,
            output_cap=65536,
            policy=MountPolicy(),
        )
    ]

    assert items[:-1] == ["got: 1", "done"]
    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.exit_code == 0
    assert not result.timed_out
    assert list(tmp_path.iterdir()) == []


async def test_stream_script_early_close_still_closes_the_stream(
    tmp_path: Path,
) -> None:
    script = "import sys, time\nprint('line1')\nsys.stdout.flush()\ntime.sleep(30)\n"

    locks = WorkdirLocks()
    gen = stream_script(
        LocalExecutor("pixi", locks),
        script=script,
        python=sys.executable,
        workdir=str(tmp_path),
        timeout=10,
        output_cap=65536,
        policy=MountPolicy(),
    )
    first = await anext(gen)
    assert first == "line1"
    await gen.aclose()

    assert list(tmp_path.iterdir()) == []
    # the stream holds the workdir lock until `stream_script` closes it
    assert not locks.lock(tmp_path.resolve()).locked()


async def test_stream_script_feeds_the_script_as_stdin_and_writes_nothing(
    tmp_path: Path,
) -> None:
    recorder = RecordingExecutor()
    script = "print('hi')\n"

    items = [
        item
        async for item in stream_script(
            recorder,  # type: ignore[arg-type]
            script=script,
            python=sys.executable,
            workdir=str(tmp_path),
            timeout=10,
            output_cap=65536,
            policy=MountPolicy(),
        )
    ]

    assert isinstance(items[-1], ExecResult)
    [call] = recorder.calls
    assert call.argv == [sys.executable, "-"]
    assert call.stdin == script
    assert call.cwd == tmp_path
    assert list(tmp_path.rglob("*")) == []


async def test_stream_script_passes_workdir_readonly_to_the_executor(
    tmp_path: Path,
) -> None:
    recorder = RecordingExecutor()

    _ = [
        item
        async for item in stream_script(
            recorder,  # type: ignore[arg-type]
            script="pass\n",
            python=sys.executable,
            workdir=str(tmp_path),
            timeout=10,
            output_cap=65536,
            policy=MountPolicy(workdir_readonly=True),
        )
    ]

    assert recorder.calls[0].policy.workdir_readonly is True
