"""Agent service FastAPI app: assistant + execution host.

`/turns` is the assistant: it accepts a turn and runs it as a detached job that
pushes its events to the api; `/cell-runs` does the same for a report's cells,
running them through the runtime's executor.

The lifespan builds a `RemoteRuntime` over the exec host when
`AgentSettings.exec_host_url` is set, else the in-process `ExecRuntime` named by
`AgentSettings.exec_runtime` (local mode), and starts it; a
`RuntimeUnavailableError` there propagates out of the lifespan, which is the
boot refusal (the process exits non-zero instead of serving turns it cannot
execute against a working runtime).
"""

import asyncio
import contextlib
import logging
import os
import signal
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse

from agent_contract.schemas import CellRunJob, TurnRequest
from pypsa_app.backend.agent.cell_jobs import run_cell_job
from pypsa_app.backend.agent.jobs import Jobs, run_turn_job
from pypsa_app.backend.agent.push import HttpPushSink, PushSink
from pypsa_app.backend.agent.settings import AgentSettings
from runner.exechost.client import ExecHostClient, RemoteRuntime
from runner.percall.runtime import ExecRuntime, build_runtime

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
            if settings.exec_host_url is not None:
                assert settings.exec_host_secret is not None  # noqa: S101 validated
                active = RemoteRuntime(
                    ExecHostClient(
                        settings.exec_host_url,
                        settings.exec_host_secret.get_secret_value(),
                    )
                )
            else:
                active = build_runtime(settings.exec_runtime, None, None)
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
    executor = runtime.executor()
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
    """Accept one report cell run, replacing any live run of the same report.

    A live run started later wins: this one is dropped (`accepted` False).
    """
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
    executor = runtime.executor()
    sink = request.app.state.sink_factory(job.push_url, job.token)
    accepted = jobs.replace(
        f"report:{job.report_id}",
        run_cell_job(job, executor, sink),
        order=job.ordered_at,
    )
    return {"accepted": accepted}


app = create_app()
