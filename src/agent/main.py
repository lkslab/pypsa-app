"""Agent service FastAPI app: assistant + execution host.

`/turns` is the assistant: it accepts a turn and runs it as a detached job that
pushes its events to the api; `/cell-runs` does the same for a report's cells.
`/figures/run` and
`/cells/run` host runner's per-call execution (`runner.percall`) for backend
features, since this container holds `/dev/kvm`.

The lifespan builds the `ExecRuntime` named by `AgentSettings.exec_runtime` and
starts it; a `RuntimeUnavailableError` there propagates out of the lifespan,
which is the boot refusal (the process exits non-zero instead of serving
turns it cannot execute against a working runtime).
"""

import asyncio
import contextlib
import json
import logging
import os
import signal
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from agent.cell_jobs import run_cell_job
from agent.jobs import Jobs, run_turn_job
from agent.push import HttpPushSink, PushSink
from agent.settings import AgentSettings
from agent_contract.schemas import CellRunJob, TurnRequest
from runner.percall.admission import VmAdmission
from runner.percall.cell_run import CellRunRequest, run_cells
from runner.percall.executor import Executor, ExecutorError
from runner.percall.figure_run import (
    FigureRunRequest,
    FigureRunResult,
    run_figure_script,
)
from runner.percall.runtime import ExecRuntime, build_runtime
from runner.settings import VmSettings

logger = logging.getLogger(__name__)


_PARENT_POLL_INTERVAL = 2.0


_ORPHAN_GRACE = 10.0


def _terminate_orphaned() -> None:
    """Ask uvicorn to shut down normally, so the lifespan teardown runs."""
    signal.raise_signal(signal.SIGTERM)


def _hard_exit() -> None:
    os._exit(1)


async def watch_parent(
    parent_pid: int,
    *,
    getppid: Callable[[], int] = os.getppid,
    interval: float = _PARENT_POLL_INTERVAL,
    on_orphan: Callable[[], None] = _terminate_orphaned,
    grace: float = _ORPHAN_GRACE,
    hard_exit: Callable[[], None] = _hard_exit,
) -> None:
    """Shut the agent down once its parent pid changes, hard-exiting after `grace`."""
    while True:
        if getppid() != parent_pid:
            break
        await asyncio.sleep(interval)
    logger.warning("parent process changed, exiting", extra={"parent_pid": parent_pid})
    on_orphan()
    await asyncio.sleep(grace)
    logger.error("agent still alive after orphan shutdown, forcing exit")
    hard_exit()


router = APIRouter()


def _http_sink(url: str, token: str) -> PushSink:
    return HttpPushSink(url, token)


def create_app(
    *,
    runtime: ExecRuntime | None = None,
    sink_factory: Callable[[str, str], PushSink] | None = None,
) -> FastAPI:
    """Build the agent app, with the lifespan building a runtime unless one is given.

    `sink_factory(push_url, token)` builds the sink a turn or a cell run pushes
    its events to; it defaults to the HTTP push to the api.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        settings = AgentSettings()
        active = runtime
        if active is None:
            admission = VmAdmission(
                settings.vm_max_vms,
                settings.vm_max_vms_per_user,
                settings.vm_admission_wait,
            )
            active = build_runtime(settings.exec_runtime, VmSettings(), admission)
            await active.start()
        app.state.runtime = active
        watchdog = (
            asyncio.create_task(watch_parent(settings.parent_pid))
            if settings.parent_pid is not None
            else None
        )
        try:
            yield
        finally:
            # Refuse new turns, let the running ones finish within the grace,
            # then cancel the rest with no terminal push, the api's reaper
            # marks those interrupted.
            await app.state.jobs.drain(settings.drain_grace)
            if watchdog is not None:
                watchdog.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await watchdog
            if runtime is None:
                await active.stop()

    app = FastAPI(title="pypsa-app agent service", lifespan=lifespan)
    app.state.jobs = Jobs()
    app.state.sink_factory = sink_factory or _http_sink
    app.include_router(router)
    return app


@router.get("/health")
def health(request: Request) -> dict[str, Any]:
    runtime: ExecRuntime = request.app.state.runtime
    return {"status": "ok", **runtime.health().model_dump()}


@router.post("/turns", status_code=202, response_model=None)
async def post_turn(
    turn_request: TurnRequest, request: Request
) -> dict[str, bool] | JSONResponse:
    """Accept one turn and run it detached, pushing its events to the api.

    `accepted` is False when that message id is already running.
    """
    jobs: Jobs = request.app.state.jobs
    if jobs.draining:
        return JSONResponse(
            status_code=503, content={"detail": "Agent service is shutting down"}
        )
    if turn_request.message_id in jobs:
        return {"accepted": False}
    runtime: ExecRuntime = request.app.state.runtime
    if not runtime.exec_allowed:
        turn_request.exec = None
    # Always the runtime's executor, never the loop's LocalExecutor default: a
    # disabled runtime hands out a refusing executor, so a tool reaching
    # `deps.executor` can never run on the host by accident.
    executor = runtime.executor_for(turn_request.user_id)
    push_url = (
        f"{turn_request.app.base_url.rstrip('/')}"
        f"/api/v1/agent/turns/{turn_request.message_id}/push"
    )
    sink = request.app.state.sink_factory(push_url, turn_request.app.turn_token)
    return {
        "accepted": jobs.start(
            turn_request.message_id, run_turn_job(turn_request, executor, sink)
        )
    }


@router.post("/cell-runs", status_code=202, response_model=None)
async def post_cell_run(
    job: CellRunJob, request: Request
) -> dict[str, bool] | JSONResponse:
    """Accept one report cell run and run it detached, pushing its events to
    the api. It replaces any live run of the same report."""
    jobs: Jobs = request.app.state.jobs
    if jobs.draining:
        return JSONResponse(
            status_code=503, content={"detail": "Agent service is shutting down"}
        )
    runtime: ExecRuntime = request.app.state.runtime
    if not runtime.exec_allowed:
        return JSONResponse(
            status_code=503,
            content={"detail": "Code execution is disabled on this instance"},
        )
    executor = runtime.executor_for(job.run.user_id)
    sink = request.app.state.sink_factory(job.push_url, job.token)
    jobs.replace(f"report:{job.report_id}", run_cell_job(job, executor, sink))
    return {"accepted": True}


@router.post("/figures/run", response_model=None)
async def post_figure_run(
    body: FigureRunRequest, request: Request
) -> FigureRunResult | JSONResponse:
    """Run one figure script, shared by the create/regenerate figure tools
    and the human pill's regenerate flow."""
    runtime: ExecRuntime = request.app.state.runtime
    if not runtime.exec_allowed:
        return JSONResponse(
            status_code=503,
            content={"detail": "Code execution is disabled on this instance"},
        )
    executor = runtime.executor_for(body.user_id)
    try:
        return await run_figure_script(
            executor,
            script=body.script,
            exec_config=body.exec,
            project=body.project,
            workdir_readonly=body.project.live_run_id is not None,
        )
    except ExecutorError as e:
        # Admission exhaustion or a VM that failed to start is retryable, not a bug.
        return JSONResponse(status_code=503, content={"detail": e.detail})


async def _cells_ndjson(
    executor: Executor, body: CellRunRequest
) -> AsyncGenerator[str]:
    async for event in run_cells(
        executor,
        cells=body.cells,
        exec_config=body.exec,
        project=body.project,
        workdir_readonly=body.project.live_run_id is not None,
    ):
        yield json.dumps(event) + "\n"


# How often `_prime` re-polls `request.is_disconnected()` while racing it
# against the priming advance below -- a point-in-time check, not a wait, so
# it has to be polled rather than awaited once.
_DISCONNECT_POLL_INTERVAL = 0.5


async def _watch_disconnect(request: Request) -> None:
    """Resolve once `request` reports its client gone.

    Sleeps before its first check, not just between later ones: a request
    body still being drained (any real POST body, as every call here is)
    makes an immediate `is_disconnected()` racy under Starlette's own
    `TestClient` -- the check and the harness's synchronous request/response
    bridge can deadlock each other when nothing has yielded to the loop yet.
    A real disconnect is still caught within one poll interval, not on the
    very first event-loop tick.
    """
    while True:
        await asyncio.sleep(_DISCONNECT_POLL_INTERVAL)
        if await request.is_disconnected():
            return


async def _prime(lines: AsyncGenerator[str], request: Request) -> str | None:
    """Advance `lines` once for its first NDJSON line, racing that advance
    against a client disconnect. `None` when the stream ended with nothing to
    report -- a clean end or a disconnect, alike, since either way there is no
    line to replay.

    `run_cells` is an async generator: nothing in it runs until this first
    advance, which is where a start-up `ExecutorError` (a busy or failed
    VM) actually raises -- propagated here via `Task.result()`, same as
    a bare `await anext(lines)` would. Priming before the `StreamingResponse`
    exists is what lets that map to a 503 instead of a broken stream after
    headers are already committed.

    But priming is itself an await this handler can be suspended on for as
    long as the first cell takes to finish, and uvicorn does not cancel a
    handler that isn't yet sending -- so a disconnect during that window
    would otherwise go unnoticed until the driver's own exec timeout, the
    whole time holding the agent-side workdir lock. Racing the two here
    means a disconnect instead cancels the priming advance and closes
    `lines` right away.

    The same cleanup covers this coroutine's own task being cancelled while
    still inside `asyncio.wait` (not just `watch` winning the race): `finally`
    always cancels whichever of `prime`/`watch` is still pending and closes
    `lines` when `prime` never finished, so neither survives this call to
    keep driving the stream -- and the child/VM behind it -- unattended.
    """
    prime = asyncio.ensure_future(anext(lines))
    watch = asyncio.ensure_future(_watch_disconnect(request))
    try:
        done, _pending = await asyncio.wait(
            {prime, watch}, return_when=asyncio.FIRST_COMPLETED
        )
        if prime in done:
            return prime.result()
        return None
    finally:
        watch.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watch
        if not prime.done():
            prime.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await prime
            await lines.aclose()


@router.post("/cells/run", response_model=None)
async def post_cells_run(
    body: CellRunRequest, request: Request
) -> StreamingResponse | JSONResponse:
    """Run one report's cells, streaming one NDJSON line per event."""
    runtime: ExecRuntime = request.app.state.runtime
    if not runtime.exec_allowed:
        return JSONResponse(
            status_code=503,
            content={"detail": "Code execution is disabled on this instance"},
        )
    executor = runtime.executor_for(body.user_id)
    lines = _cells_ndjson(executor, body)
    try:
        first_line = await _prime(lines, request)
    except StopAsyncIteration:
        first_line = None
    except ExecutorError as e:
        return JSONResponse(status_code=503, content={"detail": e.detail})

    async def _replay() -> AsyncIterator[str]:
        # `lines` holds the workdir lock for its whole life (`stream_script`'s
        # docstring); closing it deterministically here, rather than relying
        # on GC, is what unwinds that lock promptly on a client disconnect
        # that stops this generator mid-`yield`.
        async with contextlib.aclosing(lines):
            if first_line is not None:
                yield first_line
            async for line in lines:
                yield line

    return StreamingResponse(_replay(), media_type="application/x-ndjson")


app = create_app()
