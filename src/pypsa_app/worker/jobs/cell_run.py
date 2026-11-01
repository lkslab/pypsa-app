"""The `cell_run` job: the in-loop runner of one report's cell run."""

from __future__ import annotations

import asyncio
from functools import partial
from typing import TYPE_CHECKING

from pypsa_app.backend.inloop import JobRef, JobSignals, Outcomes, drive
from pypsa_app.backend.services.reports.cell_job import run_cells_job
from pypsa_app.backend.services.reports.cell_runs import BegunCellRun, begin_cell_run
from pypsa_app.backend.services.reports.run_sink import CellOutcome, CellRunSink

if TYPE_CHECKING:
    from pypsa_app.backend.inloop import InLoopRunner
    from pypsa_app.worker.jobs import Runtime
    from runner.calls.runtime import CallSurface


async def run_cell_run(
    job: JobRef,
    signals: JobSignals,
    *,
    exec: CallSurface | None,  # noqa: A002 the runner kwarg, a call surface
) -> None:
    """Claim and run the cell run of ``job.ref_id``."""

    async def run(
        begun: BegunCellRun, sink: CellRunSink, _signals: JobSignals
    ) -> CellOutcome:
        return await run_cells_job(begun, sink, surface=exec)

    await drive(
        job,
        signals,
        kind="cell_run",
        begin=lambda ref_id: asyncio.to_thread(begin_cell_run, ref_id),
        sink=lambda begun: CellRunSink(job.ref_id, begun.report_id),
        run=run,
        outcomes=Outcomes(error="error", drain="error", cancel=lambda: "cancelled"),
    )


def entry(runtime: Runtime) -> InLoopRunner:
    """The `cell_run` runner bound to the host's call surface."""
    return partial(run_cell_run, exec=runtime.exec)
