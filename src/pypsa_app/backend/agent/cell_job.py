"""The worker's `cell_run` runner: claim the run row, run its cells, persist them.

`run_cell_run` is an in-loop runner (`agent.deps.InLoopRunner`). A cancel settles
the row STOPPED, a failure or a drain cancelled past the grace ERROR, and a row
that went away ends the run without a further write.
"""

import asyncio
import contextlib
import logging
from typing import assert_never

from pypsa_app.backend.agent.deps import JobRef, JobSignals, wait_for
from pypsa_app.backend.services.reports.cell_events import (
    CellResult,
    CellRunEnd,
    CellStarted,
)
from pypsa_app.backend.services.reports.cell_run import CellRunRequest, run_cells
from pypsa_app.backend.services.reports.cell_runs import begin_cell_run
from pypsa_app.backend.services.reports.run_sink import CellRunSink
from pypsa_app.backend.settings import settings
from runner.calls.runtime import CallSurface
from runner.errors import ExecutorError

logger = logging.getLogger(__name__)


async def _forward(
    request: CellRunRequest,
    surface: CallSurface,
    sink: CellRunSink,
    gone: asyncio.Event,
) -> None:
    """Put the run's events on the sink, under the report-run timeout."""
    try:
        async with asyncio.timeout(settings.report_run_job_timeout):
            async with contextlib.aclosing(
                run_cells(
                    surface.executor,
                    cells=request.cells,
                    exec_config=request.exec,
                    project=request.project,
                    policy=request.project.policy(
                        workdir_readonly=request.workdir_readonly
                    ),
                )
            ) as events:
                async for event in events:
                    match event:
                        case CellStarted() | CellResult():
                            kept = await sink.put(event)
                        case CellRunEnd():
                            kept = await sink.put_end(event)
                        case _:
                            assert_never(event)
                    if not kept:
                        gone.set()
                        return
    except TimeoutError:
        await sink.put_end(
            CellRunEnd(outcome="timeout", detail="The run exceeded its time limit")
        )
    except ExecutorError as e:
        await sink.put_end(CellRunEnd(outcome="error", detail=e.detail))


async def run_cell_run(
    job: JobRef,
    signals: JobSignals,
    *,
    exec: CallSurface | None,  # noqa: A002 the runner kwarg, a call surface
) -> None:
    """Claim and run the cell run of ``job.ref_id``, the `cell_run` kind's runner."""
    begun = await asyncio.to_thread(begin_cell_run, job.ref_id)
    if begun is None:
        return
    sink = CellRunSink(job.ref_id, begun.report_id)
    if exec is None:
        await sink.put_end(
            CellRunEnd(
                outcome="error", detail="Code execution is disabled on this instance."
            )
        )
        await sink.finish("error")
        return
    gone = asyncio.Event()
    forward = asyncio.create_task(_forward(begun.request, exec, sink, gone))
    try:
        waited = await wait_for(forward, signals, gone)
        if waited == "gone":
            return
        if waited == "finished" and (forward.cancelled() or forward.exception()):
            logger.error(
                "Cell run job failed",
                extra={"run_id": str(job.ref_id)},
                exc_info=None if forward.cancelled() else forward.exception(),
            )
        # A run is never resumed, so anything but a cancel settles ERROR.
        await sink.finish("cancelled" if waited == "cancelled" else "error")
    except asyncio.CancelledError:
        # A drain past the grace settles ERROR under shield, then propagates.
        await asyncio.shield(sink.finish("error"))
        raise
