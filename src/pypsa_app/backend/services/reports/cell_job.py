"""The worker's `cell_run` runner: claim the run row, run its cells, persist them."""

import asyncio
import contextlib
from typing import assert_never

from pypsa_app.backend.inloop import JobRef, JobSignals, Outcomes, drive
from pypsa_app.backend.services.reports.cell_events import (
    CellResult,
    CellRunEnd,
    CellStarted,
)
from pypsa_app.backend.services.reports.cell_run import run_cells
from pypsa_app.backend.services.reports.cell_runs import BegunCellRun, begin_cell_run
from pypsa_app.backend.services.reports.run_sink import CellOutcome, CellRunSink
from pypsa_app.backend.settings import settings
from runner.calls.runtime import CallSurface
from runner.errors import ExecutorError


async def _run(
    begun: BegunCellRun,
    sink: CellRunSink,
    *,
    surface: CallSurface | None,
) -> CellOutcome:
    """Put the run's events on the sink under the report-run timeout."""
    request = begun.request
    if surface is None:
        await sink.put_end(
            CellRunEnd(
                outcome="error", detail="Code execution is disabled on this instance."
            )
        )
        return "error"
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
                        return "error"
    except TimeoutError:
        await sink.put_end(
            CellRunEnd(outcome="timeout", detail="The run exceeded its time limit")
        )
    except ExecutorError as e:
        await sink.put_end(CellRunEnd(outcome="error", detail=e.detail))
    return "error"


async def run_cell_run(
    job: JobRef,
    signals: JobSignals,
    *,
    exec: CallSurface | None,  # noqa: A002 the runner kwarg, a call surface
) -> None:
    """Claim and run the cell run of ``job.ref_id``, the `cell_run` kind's runner."""

    async def run(
        begun: BegunCellRun, sink: CellRunSink, _signals: JobSignals
    ) -> CellOutcome:
        return await _run(begun, sink, surface=exec)

    await drive(
        job,
        signals,
        kind="cell_run",
        begin=lambda ref_id: asyncio.to_thread(begin_cell_run, ref_id),
        sink=lambda begun: CellRunSink(job.ref_id, begun.report_id),
        run=run,
        outcomes=Outcomes(error="error", drain="error", cancel=lambda: "cancelled"),
    )
