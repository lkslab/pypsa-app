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
"""

import contextlib
import stat
import tempfile
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

from pydantic import BaseModel

from agent.executor import ExecResult, Executor
from agent.schemas import ExecConfig, ProjectDirInfo

SCRIPT_TEMP_PREFIX = ".script-"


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

    Exported so a mapping wrapper (`agent.figure_run`) can recognize the
    generic wording and translate it to a caller-specific message. Rendered in
    KiB below 1 MiB so a sub-MiB cap doesn't floor to "0 MiB".
    """
    mib = 1024 * 1024
    if output_max_bytes >= mib:
        size = f"{output_max_bytes / mib:g} MiB"
    else:
        size = f"{output_max_bytes / 1024:g} KiB"
    return f"The script's output exceeds {size}"


async def run_script(
    executor: Executor,
    *,
    script: str,
    exec_config: ExecConfig,
    project: ProjectDirInfo,
    output_max_bytes: int,
    readonly_paths: Sequence[Path] = (),
) -> ScriptRunResult:
    """Run `script` against the project's records and read back its output.

    `readonly_paths` are mounted read-only beside the records.

    Both temp files (the script and the reserved output path) live directly
    in the workdir, dot-prefixed so they never surface through the app's
    dot-hiding listings, and are unlinked in `finally` regardless of outcome.
    Nothing is unlinked twice: the script file is created and guarded by its
    own `finally` first, so a failure creating the output file's temp name
    still cleans it up.
    """
    workdir = Path(project.workdir)
    script_file = tempfile.NamedTemporaryFile(  # noqa: SIM115 unlinked in the finally below
        dir=workdir,
        prefix=SCRIPT_TEMP_PREFIX,
        suffix=".py",
        delete=False,
        mode="w",
        encoding="utf-8",
    )
    script_path = Path(script_file.name)
    try:
        with script_file:
            script_file.write(script)

        out_file = tempfile.NamedTemporaryFile(  # noqa: SIM115 unlinked below
            dir=workdir, prefix=SCRIPT_TEMP_PREFIX, suffix=".json", delete=False
        )
        out_path = Path(out_file.name)
        out_file.close()

        try:
            result = await executor.run(
                [exec_config.python, str(script_path), str(out_path)],
                workdir,
                exec_config.timeout,
                exec_config.output_cap,
                job="tool",
                readonly_paths=[*project.record_paths(), *readonly_paths],
            )

            if result.timed_out:
                return ScriptRunResult(
                    ok=False,
                    output=None,
                    stdout=result.stdout,
                    stderr=result.stderr,
                    exit_code=result.exit_code,
                    timed_out=True,
                    error=f"The script timed out after {exec_config.timeout} s",
                )
            if result.exit_code != 0:
                return ScriptRunResult(
                    ok=False,
                    output=None,
                    stdout=result.stdout,
                    stderr=result.stderr,
                    exit_code=result.exit_code,
                    timed_out=False,
                    error=f"The script exited with {result.exit_code}",
                )

            # lstat, never stat: the script runs inside a guest that can see
            # this path, unlink it and symlink it to any file the host
            # process can read. Refusing anything but a regular file here
            # means the read below can never follow that symlink out. A
            # script that unlinks sys.argv[1] and leaves it gone is the same
            # refusal, not a 500: lstat raises FileNotFoundError for that case.
            try:
                st = out_path.lstat()  # noqa: ASYNC240 single cheap local-FS stat
            except FileNotFoundError:
                st = None
            if st is None or not stat.S_ISREG(st.st_mode):
                return ScriptRunResult(
                    ok=False,
                    output=None,
                    stdout=result.stdout,
                    stderr=result.stderr,
                    exit_code=result.exit_code,
                    timed_out=False,
                    error=(
                        "The script replaced sys.argv[1] with something "
                        "other than a regular file"
                    ),
                )

            size = st.st_size
            if size == 0:
                error = "The script wrote nothing to sys.argv[1]"
            elif size > output_max_bytes:
                error = oversized_output_error(output_max_bytes)
            else:
                error = None

            output = (
                out_path.read_text(encoding="utf-8")  # noqa: ASYNC240 cheap local-FS read
                if error is None
                else None
            )
            return ScriptRunResult(
                ok=error is None,
                output=output,
                stdout=result.stdout,
                stderr=result.stderr,
                exit_code=result.exit_code,
                timed_out=False,
                error=error,
            )
        finally:
            out_path.unlink(missing_ok=True)  # noqa: ASYNC240 cheap local-FS call
    finally:
        script_path.unlink(missing_ok=True)  # noqa: ASYNC240 cheap local-FS call


async def stream_script(
    executor: Executor,
    *,
    script: str,
    input_text: str,
    exec_config: ExecConfig,
    project: ProjectDirInfo,
    timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
) -> AsyncIterator[str | ExecResult]:
    """Stream `script`'s stdout, handing it `input_text` to read from
    `sys.argv[1]`.

    Both temp files (the script and its input) live directly in the workdir,
    dot-prefixed, and are unlinked in `finally` whether the stream runs to
    completion or the caller closes the generator early. The child's own
    generator is closed explicitly in that same `finally`, not left for
    garbage collection: it holds the workdir lock (`executor.stream`'s
    docstring) for its whole life, so an unclosed stream would wedge every
    later call against the same workdir.
    """
    workdir = Path(project.workdir)
    script_file = tempfile.NamedTemporaryFile(  # noqa: SIM115 unlinked in the finally below
        dir=workdir,
        prefix=SCRIPT_TEMP_PREFIX,
        suffix=".py",
        delete=False,
        mode="w",
        encoding="utf-8",
    )
    script_path = Path(script_file.name)
    try:
        with script_file:
            script_file.write(script)

        input_file = tempfile.NamedTemporaryFile(  # noqa: SIM115 unlinked below
            dir=workdir,
            prefix=SCRIPT_TEMP_PREFIX,
            suffix=".json",
            delete=False,
            mode="w",
            encoding="utf-8",
        )
        input_path = Path(input_file.name)
        try:
            with input_file:
                input_file.write(input_text)

            stream = executor.stream(
                [exec_config.python, str(script_path), str(input_path)],
                workdir,
                timeout,
                exec_config.output_cap,
                readonly_paths=project.record_paths(),
            )
            async with contextlib.aclosing(stream):
                async for item in stream:
                    yield item
        finally:
            input_path.unlink(missing_ok=True)  # noqa: ASYNC240 cheap local-FS call
    finally:
        script_path.unlink(missing_ok=True)  # noqa: ASYNC240 cheap local-FS call
