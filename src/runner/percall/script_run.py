"""The generic script-running seam: `stream_script` streams one script's
stdout line by line, handing it `input_text` as `sys.argv[1]` to read - the
shape the IPython cell driver needs. The runner never inspects the script's
content, so the same seam works for any model-authored script.

The script and the input text go through the executor's `stage` mapping, so
the agent process writes nothing into the workdir: under the microVM runtime
they land in the guest's `.pypsa-app` shadow and vanish with the VM, under
the local backing the executor itself removes them after the call.
"""

import contextlib
from collections.abc import AsyncIterator
from pathlib import Path

from runner.percall.executor import ExecResult, Executor, stage_path
from runner.percall.models import ExecConfig, ExecProject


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
