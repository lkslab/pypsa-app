"""Agent service FastAPI app.

The lifespan builds the `ExecRuntime` named by `AgentSettings.exec_runtime` and
starts it; a `RuntimeUnavailableError` there propagates out of the lifespan,
which is the boot refusal (the process exits non-zero instead of serving
turns it cannot execute against a working runtime).
"""

import contextlib
import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from agent.cell_run import CellRunRequest, run_cells
from agent.executor import Executor, ExecutorError
from agent.figure_run import FigureRunRequest, FigureRunResult, run_figure_script
from agent.loop import turn_sse
from agent.runtime import ExecRuntime, build_runtime
from agent.schemas import TurnRequest
from agent.settings import AgentSettings
from agent.title import TitleRequest, TitleResponse, generate_title


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = AgentSettings()
    runtime = build_runtime(settings)
    await runtime.start()
    app.state.runtime = runtime
    try:
        yield
    finally:
        await runtime.stop()


app = FastAPI(title="pypsa-app agent service", lifespan=lifespan)


@app.get("/health")
def health(request: Request) -> dict[str, Any]:
    runtime: ExecRuntime = request.app.state.runtime
    return {"status": "ok", **runtime.health().model_dump()}


@app.post("/turns")
def post_turn(turn_request: TurnRequest, request: Request) -> StreamingResponse:
    """Run one turn. The SSE stream is the turn."""
    runtime: ExecRuntime = request.app.state.runtime
    if not runtime.exec_allowed:
        turn_request.exec = None
    # Always the runtime's executor, never the loop's LocalExecutor default: a
    # disabled runtime hands out a refusing executor, so a tool reaching
    # `deps.executor` can never run on the host by accident.
    executor = runtime.executor_for(turn_request.user_id)
    return StreamingResponse(
        turn_sse(turn_request, executor=executor), media_type="text/event-stream"
    )


@app.post("/figures/run", response_model=None)
async def post_figure_run(
    body: FigureRunRequest, request: Request
) -> FigureRunResult | JSONResponse:
    """Run one figure script, shared by the create/regenerate figure tools
    and the human pill's regenerate flow (in-process in local mode, over this
    route in server mode)."""
    runtime: ExecRuntime = request.app.state.runtime
    if not runtime.exec_allowed:
        return JSONResponse(
            status_code=503,
            content={"detail": "Code execution is disabled on this instance"},
        )
    executor = runtime.executor_for(body.user_id)
    try:
        return await run_figure_script(
            executor, script=body.script, exec_config=body.exec, project=body.project
        )
    except ExecutorError as e:
        # Mirrors tools._run_exec's own mapping: admission exhaustion or a
        # sandbox that failed to start is a retryable service condition, not
        # a server bug.
        return JSONResponse(status_code=503, content={"detail": e.detail})


async def _cells_ndjson(
    executor: Executor, body: CellRunRequest
) -> AsyncGenerator[str]:
    async for event in run_cells(
        executor, cells=body.cells, exec_config=body.exec, project=body.project
    ):
        yield json.dumps(event) + "\n"


@app.post("/cells/run", response_model=None)
async def post_cells_run(
    body: CellRunRequest, request: Request
) -> StreamingResponse | JSONResponse:
    """Run one report's cells, shared by the report run route (in-process in
    local mode, over this route in server mode). Streams one NDJSON line per
    `run_cells` event."""
    runtime: ExecRuntime = request.app.state.runtime
    if not runtime.exec_allowed:
        return JSONResponse(
            status_code=503,
            content={"detail": "Code execution is disabled on this instance"},
        )
    executor = runtime.executor_for(body.user_id)
    lines = _cells_ndjson(executor, body)
    try:
        # `run_cells` is an async generator: nothing in it runs until this
        # first advance, which is where a start-up ExecutorError (a busy or
        # failed sandbox) actually raises. Priming it here, before building
        # the StreamingResponse, is what lets that map to a 503 instead of
        # a broken stream after headers are already committed.
        first_line = await anext(lines)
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


@app.post("/titles")
async def post_title(body: TitleRequest) -> TitleResponse:
    """Generate a session title. Needs no exec runtime."""
    return TitleResponse(title=await generate_title(body))
