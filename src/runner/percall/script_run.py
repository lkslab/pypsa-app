"""The generic script-running seam: one script, one reserved output path
passed as `sys.argv[1]`, shared by every caller that hands the model a script
to execute against a project's records.

`run_script` collects the whole run and reads the output file back once.
`stream_script` instead streams the child's stdout line by line, handing it
`input_text` as `sys.argv[1]` to read rather than a path to write - the shape
the (future) IPython cell driver needs. The runner never inspects the
script's content, only its declared output file or its stdout, so the same
seam works for a model-authored script and a Prefect flow driving a stored
`generate.py` bundle.

The script and any input text go through the executor's `stage` mapping, so
the agent process writes nothing into the workdir: under the microVM runtime
they land in the guest's `.pypsa-app` shadow and vanish with the VM, under
the local backing the executor itself removes them after the call. Only
`run_script`'s output file exists on the host - written by the script into
a per-call host scratch dir bound read-write at its own path, so a read-only
workdir (a live run on the project) never blocks it - and the scratch dir is
removed here after the read-back.
"""

import contextlib
import os
import shutil
import tempfile
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

from pydantic import BaseModel

from runner.percall.executor import ExecResult, Executor, stage_path
from runner.percall.files import open_verified
from runner.percall.models import ExecConfig, ExecProject


class ScriptRunResult(BaseModel):
    ok: bool
    output: str | None
    stdout: str
    stderr: str
    exit_code: int
    timed_out: bool
    error: str | None


def oversized_output_error(output_max_bytes: int) -> str:
    """The message `run_script` reports when sys.argv[1] exceeds its cap.

    Exported so a mapping wrapper (`runner.percall.figure_run`) can recognize the
    generic wording and translate it to a caller-specific message. Rendered in
    KiB below 1 MiB so a sub-MiB cap doesn't floor to "0 MiB".
    """
    mib = 1024 * 1024
    if output_max_bytes >= mib:
        size = f"{output_max_bytes / mib:g} MiB"
    else:
        size = f"{output_max_bytes / 1024:g} KiB"
    return f"The script's output exceeds {size}"


def _failure(result: ExecResult, error: str) -> ScriptRunResult:
    return ScriptRunResult(
        ok=False,
        output=None,
        stdout=result.stdout,
        stderr=result.stderr,
        exit_code=result.exit_code,
        timed_out=result.timed_out,
        error=error,
    )


def _read_output(
    result: ExecResult, out_path: Path, output_max_bytes: int
) -> ScriptRunResult:
    """Read the script's declared output back from the host, refusing any
    swap.

    The script runs inside a guest that can see this path and symlink it to
    any file the host process can read, so the read goes through
    `open_verified` and only the regular file the pre-open check saw is ever
    read. The reserved name is never pre-created, so a script that wrote
    nothing leaves no file at all - the same refusal as an empty one - while
    a symlink or any other non-regular replacement gets its own message.
    """
    try:
        handle = open_verified(out_path)
    except FileNotFoundError:
        return _failure(result, "The script wrote nothing to sys.argv[1]")
    except OSError:
        return _failure(
            result,
            "The script replaced sys.argv[1] with something other than a regular file",
        )
    with handle:
        size = os.fstat(handle.fileno()).st_size
        if size == 0:
            return _failure(result, "The script wrote nothing to sys.argv[1]")
        if size > output_max_bytes:
            return _failure(result, oversized_output_error(output_max_bytes))
        output = handle.read().decode("utf-8")
    return ScriptRunResult(
        ok=True,
        output=output,
        stdout=result.stdout,
        stderr=result.stderr,
        exit_code=result.exit_code,
        timed_out=False,
        error=None,
    )


async def run_script(
    executor: Executor,
    *,
    script: str,
    exec_config: ExecConfig,
    project: ExecProject,
    output_max_bytes: int,
    readonly_paths: Sequence[Path] = (),
    workdir_readonly: bool = False,
) -> ScriptRunResult:
    """Run `script` against the project's records and read back its output.

    `readonly_paths` are mounted read-only beside the records.

    The script is staged through the executor. The output path is a file the
    script itself creates in a fresh host scratch dir (a read-write bind), so
    it works with `workdir_readonly`; the dir is removed regardless of outcome.
    """
    workdir = Path(project.workdir)
    script_rel = stage_path(".py")
    scratch = Path(tempfile.mkdtemp(prefix="pypsa-app-script-"))
    out_path = scratch / "output.json"
    try:
        result = await executor.run(
            [exec_config.python, str(workdir / script_rel), str(out_path)],
            workdir,
            exec_config.timeout,
            exec_config.output_cap,
            job="tool",
            readonly_paths=[*project.record_paths(), *readonly_paths],
            stage={script_rel: script},
            workdir_readonly=workdir_readonly,
            writable_paths=[scratch],
        )

        if result.timed_out:
            return _failure(
                result, f"The script timed out after {exec_config.timeout} s"
            )
        if result.exit_code != 0:
            return _failure(result, f"The script exited with {result.exit_code}")
        return _read_output(result, out_path, output_max_bytes)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


async def stream_script(
    executor: Executor,
    *,
    script: str,
    input_text: str,
    exec_config: ExecConfig,
    project: ExecProject,
    timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
    workdir_readonly: bool = False,
) -> AsyncIterator[str | ExecResult]:
    """Stream `script`'s stdout, handing it `input_text` to read from
    `sys.argv[1]`.

    Script and input both go through `stage`, so nothing is written here.
    The child's own generator is closed explicitly in the `finally`, not left
    for garbage collection: it holds the workdir lock (`executor.stream`'s
    docstring) for its whole life, so an unclosed stream would wedge every
    later call against the same workdir.
    """
    workdir = Path(project.workdir)
    script_rel = stage_path(".py")
    input_rel = stage_path(".json")

    stream = executor.stream(
        [exec_config.python, str(workdir / script_rel), str(workdir / input_rel)],
        workdir,
        timeout,
        exec_config.output_cap,
        readonly_paths=project.record_paths(),
        stage={script_rel: script, input_rel: input_text},
        workdir_readonly=workdir_readonly,
    )
    async with contextlib.aclosing(stream):
        async for item in stream:
            yield item
