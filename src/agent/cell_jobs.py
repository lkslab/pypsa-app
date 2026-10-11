"""Detached cell-run jobs: a report's cells run on the agent and push their
events to the api's run push route.

`run_cell_job` drives `run_cells` under the job's timeout, pushes every event
through a `Pusher`, and settles the run with a final batch. The `end` event
carries the run's outcome; a stream that stops without one finishes `error` and
the api settles the row.
"""

import asyncio
import contextlib
import logging

from agent.jobs import DEADLINE_SLACK, close_job, wait_for_child
from agent.push import Outcome, Pusher, PushSink
from agent_contract.schemas import CellRunJob
from runner.percall.cell_run import run_cells
from runner.percall.executor import Executor, ExecutorError

logger = logging.getLogger(__name__)


class _Run:
    """What the child task learned while forwarding the run's events."""

    def __init__(self) -> None:
        # Only an `end` event with outcome `done` makes this `complete`.
        self.outcome: Outcome = "error"


async def _forward(
    job: CellRunJob, executor: Executor, pusher: Pusher, run: _Run
) -> None:
    """Forward the run's events to the pusher, under the job's timeout."""
    try:
        async with asyncio.timeout(job.timeout):
            async with contextlib.aclosing(
                run_cells(
                    executor,
                    cells=job.run.cells,
                    exec_config=job.run.exec,
                    project=job.run.project,
                    workdir_readonly=job.run.project.live_run_id is not None,
                )
            ) as events:
                async for event in events:
                    name = event.pop("event")
                    if name == "end":
                        run.outcome = (
                            "complete" if event.get("outcome") == "done" else "error"
                        )
                    pusher.put(name, event)
    except TimeoutError:
        run.outcome = "error"
        pusher.put(
            "end", {"outcome": "timeout", "detail": "The run exceeded its time limit"}
        )
    except ExecutorError as e:
        run.outcome = "error"
        pusher.put("end", {"outcome": "error", "detail": e.detail})


async def run_cell_job(job: CellRunJob, executor: Executor, sink: PushSink) -> None:
    """Run one report's cells and push their events, ending in a final batch."""
    loop = asyncio.get_running_loop()
    pusher = Pusher(sink, deadline=loop.time() + job.timeout + DEADLINE_SLACK)
    run = _Run()
    pusher.start()
    child = asyncio.create_task(_forward(job, executor, pusher, run))
    try:
        waited = await wait_for_child(child, pusher)
        if waited == "gone":
            return
        if waited == "cancelled":
            run.outcome = "cancelled"
        else:
            try:
                await child
            except Exception:
                logger.exception(
                    "Cell run job failed",
                    extra={"run_id": job.run_id, "report_id": job.report_id},
                )
                run.outcome = "error"
        if not await pusher.finish(run.outcome) and not pusher.gone.is_set():
            logger.warning("Final push was never acked", extra={"run_id": job.run_id})
    finally:
        await close_job(pusher, sink)


__all__ = ["run_cell_job"]
