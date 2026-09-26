"""The figure-script runner: one script, one JSON output, shared by the
`create_figure`/`regenerate_figure` tools and the human pill's regenerate flow.

The script convention is fixed: it receives the output path as `sys.argv[1]`
and writes a figure spec (following the figure guide) there as JSON. The
runner never inspects the script's content, only its declared output file,
so the same seam works for a model-authored script and a Prefect flow driving
a stored `generate.py` bundle.
"""

import stat
import tempfile
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel

from agent.executor import Executor
from agent.schemas import ExecConfig, ProjectDirInfo

# The figure guide caps a chart's own data. This is a hard ceiling on the
# whole output file so a runaway script can't hand the model (or the API,
# which stores the result) an unbounded blob.
FIGURE_JSON_MAX_BYTES = 8 * 1024 * 1024


class FigureRunRequest(BaseModel):
    user_id: str
    script: str
    exec: ExecConfig
    project: ProjectDirInfo


class FigureRunResult(BaseModel):
    ok: bool
    figure_json: str | None
    stdout: str
    stderr: str
    exit_code: int
    timed_out: bool
    error: str | None


async def run_figure_script(
    executor: Executor,
    *,
    script: str,
    exec_config: ExecConfig,
    project: ProjectDirInfo,
    readonly_paths: Sequence[Path] = (),
) -> FigureRunResult:
    """Run `script` against the project's records and read back its output.

    `readonly_paths` are mounted read-only beside the records (the knowledge
    root, for a playground script that imports the toy models); the host
    runtime reads them as-is.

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
        prefix=".figure-",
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
            dir=workdir, prefix=".figure-", suffix=".json", delete=False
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
                return FigureRunResult(
                    ok=False,
                    figure_json=None,
                    stdout=result.stdout,
                    stderr=result.stderr,
                    exit_code=result.exit_code,
                    timed_out=True,
                    error=f"The script timed out after {exec_config.timeout} s",
                )
            if result.exit_code != 0:
                return FigureRunResult(
                    ok=False,
                    figure_json=None,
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
                return FigureRunResult(
                    ok=False,
                    figure_json=None,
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
            elif size > FIGURE_JSON_MAX_BYTES:
                error = "figure.json exceeds 8 MiB"
            else:
                error = None

            figure_json = (
                out_path.read_text(encoding="utf-8")  # noqa: ASYNC240 cheap local-FS read
                if error is None
                else None
            )
            return FigureRunResult(
                ok=error is None,
                figure_json=figure_json,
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
