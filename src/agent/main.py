"""Agent service FastAPI app."""

from fastapi import FastAPI
from fastapi.responses import StreamingResponse

from agent.loop import turn_events
from agent.schemas import TurnRequest

app = FastAPI(title="pypsa-app agent service")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/turns")
def post_turn(request: TurnRequest) -> StreamingResponse:
    """Run one turn. The SSE stream is the turn."""
    return StreamingResponse(turn_events(request), media_type="text/event-stream")
