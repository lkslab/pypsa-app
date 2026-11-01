"""The domain of the worker's `cell_run` job: run a begun report run's cells."""

import asyncio
import contextlib
from typing import assert_never

from pypsa_app.backend.services.reports.cell_events import (
    CellResult,
    CellRunEnd,
    CellStarted,
)
from pypsa_app.backend.services.reports.cell_run import run_cells
from pypsa_app.backend.services.reports.cell_runs import BegunCellRun
from pypsa_app.backend.services.reports.run_sink import CellOutcome, CellRunSink
from pypsa_app.backend.settings import settings
from runner.calls.runtime import CallSurface
from runner.errors import ExecutorError


async def run_cells_job(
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
