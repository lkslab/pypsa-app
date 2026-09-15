"""Agent service FastAPI app.

The lifespan builds the `ExecRuntime` named by `AgentSettings.exec_runtime` and
starts it; a `RuntimeUnavailableError` there propagates out of the lifespan,
which is the boot refusal (the process exits non-zero instead of serving
turns it cannot execute against a working runtime).
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from agent.loop import turn_sse
from agent.runtime import ExecRuntime, build_runtime
from agent.schemas import TurnRequest
from agent.settings import AgentSettings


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
