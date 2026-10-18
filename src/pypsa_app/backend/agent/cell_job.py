"""The worker's `cell_run` runner: claim the run row, run its cells, persist them.

`run_cell_run` is an in-loop runner (`worker.loop.InLoopRunner`). It claims the
row through `begin_cell_run`, runs the driver over the runtime's executor under
the report-run timeout and lands each event through a `CellRunSink`. A cancel
settles the row STOPPED, a stop (the worker draining) or a failure ERROR, and a
row that went away ends the run without a further write.
"""

import asyncio
import contextlib
import logging
from typing import Literal

from pypsa_app.backend.agent.deps import JobRef
from pypsa_app.backend.services.reports.cell_runs import begin_cell_run
from pypsa_app.backend.services.reports.run_sink import CellRunSink
from pypsa_app.backend.settings import settings
from pypsa_app.worker.loop import JobSignals
from runner.percall.cell_run import CellRunRequest, run_cells
from runner.percall.executor import ExecutorError
from runner.percall.runtime import ExecRuntime

logger = logging.getLogger(__name__)

Waited = Literal["gone", "cancelled", "stopped", "finished"]


async def _forward(
    request: CellRunRequest,
    runtime: ExecRuntime,
    sink: CellRunSink,
    gone: asyncio.Event,
) -> None:
    """Put the run's events on the sink, under the report-run timeout."""
    try:
        async with asyncio.timeout(settings.report_run_job_timeout):
            async with contextlib.aclosing(
                run_cells(
                    runtime.executor(),
                    cells=request.cells,
                    exec_config=request.exec,
                    project=request.project,
                    policy=request.project.policy(
                        workdir_readonly=request.project.live_run_id is not None
                    ),
                )
            ) as events:
                async for event in events:
                    name = event.pop("event")
                    if not await sink.put(name, event):
                        gone.set()
                        return
    except TimeoutError:
        await sink.put(
            "end", {"outcome": "timeout", "detail": "The run exceeded its time limit"}
        )
    except ExecutorError as e:
        await sink.put("end", {"outcome": "error", "detail": e.detail})


async def _wait_for(
    task: asyncio.Task[None], signals: JobSignals, gone: asyncio.Event
) -> Waited:
    """Wait for `task` to end, or for the row to go, a cancel or the worker's stop.

    A task still running when a signal wins is cancelled and awaited.
    """
    watchers = [
        asyncio.create_task(event.wait())
        for event in (gone, signals.cancel, signals.stop)
    ]
    try:
        await asyncio.wait({task, *watchers}, return_when=asyncio.FIRST_COMPLETED)
        if gone.is_set():
            return "gone"
        if task.done():
            return "finished"
        return "cancelled" if signals.cancel.is_set() else "stopped"
    finally:
        for pending in (task, *watchers):
            pending.cancel()
        await asyncio.gather(task, *watchers, return_exceptions=True)


async def run_cell_run(
    job: JobRef, signals: JobSignals, *, runtime: ExecRuntime
) -> None:
    """Claim and run the cell run of ``job.ref_id``, the `cell_run` kind's runner."""
    begun = await asyncio.to_thread(begin_cell_run, job.ref_id)
    if begun is None:
        return
    sink = CellRunSink(job.ref_id, begun.report_id)
    gone = asyncio.Event()
    forward = asyncio.create_task(_forward(begun.request, runtime, sink, gone))
    waited = await _wait_for(forward, signals, gone)
    if waited == "gone":
        return
    if waited == "finished" and (forward.cancelled() or forward.exception()):
        logger.error(
            "Cell run job failed",
            extra={"run_id": str(job.ref_id)},
            exc_info=None if forward.cancelled() else forward.exception(),
        )
    # Anything but a cancel leaves a row that never reported an outcome ERROR,
    # a run is never resumed.
    await sink.finish("cancelled" if waited == "cancelled" else "error")
