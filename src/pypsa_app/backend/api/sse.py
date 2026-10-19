"""Response class for server-sent event streams."""

from starlette.responses import StreamingResponse


class EventStreamResponse(StreamingResponse):
    media_type = "text/event-stream"
