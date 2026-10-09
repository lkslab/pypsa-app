"""run_figure_script: a thin mapping wrapper over the generic script-running
seam (`runner.percall.script_run.run_script`), shared by the
`create_figure`/`regenerate_figure` tools and the human pill's regenerate flow.

The script convention is fixed: it receives the output path as `sys.argv[1]`
and writes a figure spec (following the figure guide) there as JSON.
"""

from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel

from runner.percall.executor import Executor
from runner.percall.models import ExecConfig, ExecProject
from runner.percall.script_run import oversized_output_error, run_script

# The figure guide caps a chart's own data. This is a hard ceiling on the
# whole output file so a runaway script can't hand the model (or the API,
# which stores the result) an unbounded blob.
FIGURE_JSON_MAX_BYTES = 8 * 1024 * 1024

_OVERSIZED_ERROR = oversized_output_error(FIGURE_JSON_MAX_BYTES)


class FigureRunRequest(BaseModel):
    user_id: str
    script: str
    exec: ExecConfig
    project: ExecProject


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
    project: ExecProject,
    readonly_paths: Sequence[Path] = (),
    workdir_readonly: bool = False,
) -> FigureRunResult:
    """Run `script` against the project's records and read back its figure
    spec, via the generic `run_script` seam.

    `readonly_paths` are mounted read-only beside the records (the knowledge
    root, for a playground script that imports the toy models).

    Translates the seam's generic oversized-output message into the
    figure-specific wording callers already expect; every other message is
    generic enough to keep verbatim.
    """
    result = await run_script(
        executor,
        script=script,
        exec_config=exec_config,
        project=project,
        output_max_bytes=FIGURE_JSON_MAX_BYTES,
        readonly_paths=readonly_paths,
        workdir_readonly=workdir_readonly,
    )
    error: str | None
    if result.error == _OVERSIZED_ERROR:
        error = "figure.json exceeds 8 MiB"
    else:
        error = result.error
    return FigureRunResult(
        ok=result.ok,
        figure_json=result.output,
        stdout=result.stdout,
        stderr=result.stderr,
        exit_code=result.exit_code,
        timed_out=result.timed_out,
        error=error,
    )
