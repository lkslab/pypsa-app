"""run_script/stream_script: the generic VM-run script-running seam,
seamed through LocalExecutor and a real python3 (mirrors
tests/test_agent_executor.py's seam). run_figure_script's own behavioral
suite lives in tests/test_agent_figure_run.py."""

import json
import sys
from pathlib import Path
from typing import Any

from agent.executor import ExecResult, LocalExecutor, workdir_lock
from agent.schemas import ExecConfig, ProjectDirInfo
from agent.script_run import oversized_output_error, run_script, stream_script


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


def _project(workdir: Path) -> ProjectDirInfo:
    return ProjectDirInfo(project_id="p1", workdir=str(workdir))


async def test_script_writing_output_returns_ok_with_the_text(tmp_path: Path) -> None:
    script = "import json, sys\njson.dump({'kind': 'plot'}, open(sys.argv[1], 'w'))\n"

    result = await run_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(),
        project=_project(tmp_path),
        output_max_bytes=8 * 1024 * 1024,
    )

    assert result.ok is True
    assert result.error is None
    assert result.exit_code == 0
    assert result.output is not None
    assert json.loads(result.output) == {"kind": "plot"}


async def test_failing_script_returns_ok_false_with_stderr_and_exit_code(
    tmp_path: Path,
) -> None:
    script = "import sys\nsys.stderr.write('boom')\nsys.exit(2)\n"

    result = await run_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(),
        project=_project(tmp_path),
        output_max_bytes=8 * 1024 * 1024,
    )

    assert result.ok is False
    assert result.exit_code == 2
    assert "boom" in result.stderr
    assert result.error == "The script exited with 2"
    assert result.output is None


async def test_script_writing_nothing_reports_the_argv_message(tmp_path: Path) -> None:
    script = "pass\n"

    result = await run_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(),
        project=_project(tmp_path),
        output_max_bytes=8 * 1024 * 1024,
    )

    assert result.ok is False
    assert result.error == "The script wrote nothing to sys.argv[1]"
    assert result.output is None


async def test_oversized_output_is_refused(tmp_path: Path) -> None:
    cap = 1024 * 1024
    script = f"import sys\nopen(sys.argv[1], 'w').write('a' * ({cap} + 1))\n"

    result = await run_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(),
        project=_project(tmp_path),
        output_max_bytes=cap,
    )

    assert result.ok is False
    assert result.output is None
    assert result.error == oversized_output_error(cap)


def test_oversized_output_error_renders_sub_mib_caps_in_kib() -> None:
    assert oversized_output_error(512 * 1024) == "The script's output exceeds 512 KiB"
    assert (
        oversized_output_error(8 * 1024 * 1024) == "The script's output exceeds 8 MiB"
    )


async def test_unlinked_output_is_refused_not_a_500(tmp_path: Path) -> None:
    """A script that writes sys.argv[1] and unlinks it again leaves nothing
    to read back; that must come back as the wrote-nothing refusal, not an
    unhandled FileNotFoundError."""
    script = (
        "import os, sys\nopen(sys.argv[1], 'w').write('x')\nos.unlink(sys.argv[1])\n"
    )

    result = await run_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(),
        project=_project(tmp_path),
        output_max_bytes=8 * 1024 * 1024,
    )

    assert result.ok is False
    assert result.output is None
    assert result.error == "The script wrote nothing to sys.argv[1]"


async def test_symlinked_output_is_refused_not_read(tmp_path: Path) -> None:
    """A script that symlinks sys.argv[1] elsewhere must not have that
    target read back to the caller as output."""
    workdir = tmp_path / "work"
    workdir.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("do not leak")
    script = f"import os, sys\nos.symlink({str(secret)!r}, sys.argv[1])\n"

    result = await run_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(),
        project=_project(workdir),
        output_max_bytes=8 * 1024 * 1024,
    )

    assert result.ok is False
    assert result.output is None
    assert result.error == (
        "The script replaced sys.argv[1] with something other than a regular file"
    )
    assert secret.read_text() == "do not leak"


async def test_temp_files_are_gone_afterwards(tmp_path: Path) -> None:
    script = "import json, sys\njson.dump({}, open(sys.argv[1], 'w'))\n"

    await run_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(),
        project=_project(tmp_path),
        output_max_bytes=8 * 1024 * 1024,
    )

    assert list(tmp_path.iterdir()) == []  # noqa: ASYNC240 single cheap local-FS listing


async def test_timed_out_script_reports_the_timeout_message(tmp_path: Path) -> None:
    script = "import time\ntime.sleep(300)\n"

    result = await run_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(timeout=1),
        project=_project(tmp_path),
        output_max_bytes=8 * 1024 * 1024,
    )

    assert result.ok is False
    assert result.timed_out is True
    assert result.error == "The script timed out after 1 s"
    assert result.output is None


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
        )
    ]

    assert items[:-1] == ["got: hello", "done"]
    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.exit_code == 0
    assert not result.timed_out
    assert list(tmp_path.iterdir()) == []  # noqa: ASYNC240 single cheap local-FS listing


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
    )
    first = await anext(gen)
    assert first == "line1"
    await gen.aclose()

    assert list(tmp_path.iterdir()) == []  # noqa: ASYNC240 single cheap local-FS listing
    # The inner executor.stream() generator holds the workdir lock for its
    # whole life; if stream_script dropped the explicit aclose() and left it
    # to garbage collection instead, this would still be held (or wedged)
    # here, deadlocking every later call against the same workdir.
    assert not workdir_lock(
        tmp_path.resolve()  # noqa: ASYNC240 single cheap local-FS resolve
    ).locked()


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
        readonly_paths: Any = (),
        stage: dict[str, str] | None = None,
        workdir_readonly: bool = False,
        writable_paths: Any = (),
    ) -> ExecResult:
        self.calls.append(
            {
                "argv": argv,
                "cwd": cwd,
                "stage": dict(stage or {}),
                "workdir_readonly": workdir_readonly,
                "writable_paths": list(writable_paths),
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
        readonly_paths: Any = (),
        stage: dict[str, str] | None = None,
        workdir_readonly: bool = False,
        writable_paths: Any = (),
    ) -> Any:
        self.calls.append(
            {
                "argv": argv,
                "cwd": cwd,
                "stage": dict(stage or {}),
                "workdir_readonly": workdir_readonly,
                "writable_paths": list(writable_paths),
            }
        )
        yield ExecResult(
            stdout="", stderr="", exit_code=0, truncated=False, timed_out=False
        )


async def test_run_script_stages_the_script_and_writes_nothing_itself(
    tmp_path: Path,
) -> None:
    """The agent process hands the script over via `stage` instead of writing
    it into the workdir: with an executor that writes nothing, the workdir
    stays empty."""
    recorder = _StageRecordingExecutor()
    script = "print(1)\n"

    await run_script(
        recorder,
        script=script,
        exec_config=_exec_config(),
        project=_project(tmp_path),
        output_max_bytes=8 * 1024 * 1024,
    )

    [call] = recorder.calls
    [(rel, staged)] = call["stage"].items()
    assert rel.startswith(".pypsa-app/")
    assert rel.endswith(".py")
    assert staged == script
    assert call["argv"][0] == sys.executable
    assert call["argv"][1] == str(tmp_path / rel)
    out_arg = Path(call["argv"][2])
    assert call["writable_paths"] == [out_arg.parent]
    assert not out_arg.parent.is_relative_to(tmp_path)
    assert list(tmp_path.rglob("*")) == []  # noqa: ASYNC240 cheap test-dir scan


async def test_missing_output_reports_the_wrote_nothing_message(
    tmp_path: Path,
) -> None:
    """The reserved output path is never pre-created, so a script that writes
    nothing leaves no file at all - the same refusal as an empty one."""
    recorder = _StageRecordingExecutor()

    result = await run_script(
        recorder,
        script="pass\n",
        exec_config=_exec_config(),
        project=_project(tmp_path),
        output_max_bytes=8 * 1024 * 1024,
    )

    assert result.ok is False
    assert result.error == "The script wrote nothing to sys.argv[1]"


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
    assert list(tmp_path.rglob("*")) == []  # noqa: ASYNC240 cheap test-dir scan


async def test_run_script_output_round_trips_through_a_scratch_dir_not_the_workdir(
    tmp_path: Path,
) -> None:
    """The output lands in a host scratch dir, so a read-only workdir never
    blocks it; the dir is gone afterwards and the workdir stays empty."""
    seen: dict[str, Any] = {}

    class _Writer(_StageRecordingExecutor):
        async def run(self, argv: list[str], *args: Any, **kw: Any) -> ExecResult:
            seen["scratch"] = Path(argv[2]).parent
            seen["kw"] = kw
            Path(argv[2]).write_text('{"ok": 1}')  # noqa: ASYNC240 cheap local write
            return await super().run(argv, *args, **kw)

    result = await run_script(
        _Writer(),
        script="pass\n",
        exec_config=_exec_config(),
        project=_project(tmp_path),
        output_max_bytes=1024,
        workdir_readonly=True,
    )

    assert result.ok is True
    assert result.output == '{"ok": 1}'
    assert seen["kw"]["workdir_readonly"] is True
    assert seen["kw"]["writable_paths"] == [seen["scratch"]]
    assert not seen["scratch"].exists()
    assert list(tmp_path.iterdir()) == []  # noqa: ASYNC240 single cheap local-FS listing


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
            workdir_readonly=True,
        )
    ]

    assert recorder.calls[0]["workdir_readonly"] is True
