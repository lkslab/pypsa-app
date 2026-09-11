"""Console-tail generators over a run's app-side log (``services/run_storage.py``).

Both ``console_sse`` and ``console_text`` share one polling loop
(``_tail_chunks``): read ``stdout.log`` by byte offset, yield whatever is
new, and — once a read comes back empty — check the row's own status rather
than trusting the file alone, since the flow (``tasks/run_flow.py``) may
still be writing after the compute backend's job itself has finished. A run
is done for these generators' purposes once the row reads terminal *and* one
further read still comes back empty, which is what lets a line written in
the narrow window between an empty read and the row settling still reach the
caller instead of being dropped.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Run
from pypsa_app.backend.services import run_storage
from pypsa_app.backend.services.run_status import TERMINAL_STATUSES

if TYPE_CHECKING:
    import uuid
    from collections.abc import AsyncIterator

# How long a poll waits before re-reading a run whose log has nothing new yet.
LOG_POLL_INTERVAL = 0.5

# One read at a time, generous enough that a chatty run rarely needs a second
# round trip per poll.
_CHUNK_SIZE = 65536


def sse_frame(message: str) -> bytes:
    """Frame one log message as a single SSE event.

    Shared by every console/log stream in the app (a local run's Prefect
    lines in ``run_live.py``, an HPC run's Snakedispatch lines in
    ``run_remote.py``, and this module's own console tail). A message with
    embedded newlines (a traceback) needs one ``data:`` line per physical
    line, mirroring sse-starlette's own framing, since a bare line that
    happened to start with ``event:`` would otherwise read as SSE control
    syntax instead of log content, and everything past the first embedded
    blank line would silently vanish rather than continuing the same event.
    """
    body = "".join(f"data: {part}\n" for part in message.split("\n"))
    return (body + "\n").encode()


def _row_terminal(run_id: uuid.UUID) -> bool:
    """True once the run's row itself has settled terminal, or vanished."""
    with new_session() as db:
        run = db.get(Run, run_id)
        return run is None or run.status in TERMINAL_STATUSES


async def _tail_chunks(run_id: uuid.UUID) -> AsyncIterator[bytes]:
    """Yield the console log's bytes as they land, by offset.

    Keeps reading (and yielding) while a chunk comes back non-empty. On an
    empty read, checks the row: terminal drains every remaining chunk (to
    catch a backlog, however large, that landed in the gap between the
    empty read and the status check) before stopping for good; not yet
    terminal sleeps for ``LOG_POLL_INTERVAL`` and tries again.
    """
    offset = 0
    while True:
        chunk = await asyncio.to_thread(
            run_storage.read_console, run_id, offset, _CHUNK_SIZE
        )
        if chunk:
            offset += len(chunk)
            yield chunk
            continue
        if await asyncio.to_thread(_row_terminal, run_id):
            while chunk := await asyncio.to_thread(
                run_storage.read_console, run_id, offset, _CHUNK_SIZE
            ):
                offset += len(chunk)
                yield chunk
            return
        await asyncio.sleep(LOG_POLL_INTERVAL)


async def console_sse(run_id: uuid.UUID) -> AsyncIterator[bytes]:
    """SSE-framed console stream: one frame per whole line, ``event: done``
    once the run has settled and the log is drained.

    A chunk boundary rarely lines up with a newline, so a partial trailing
    line is buffered and carried into the next chunk rather than framed
    early; whatever is left unterminated once the stream itself ends is
    flushed as one final frame.
    """
    buffer = b""
    async for chunk in _tail_chunks(run_id):
        buffer += chunk
        *lines, buffer = buffer.split(b"\n")
        for line in lines:
            yield sse_frame(line.decode("utf-8", errors="replace"))
    if buffer:
        yield sse_frame(buffer.decode("utf-8", errors="replace"))
    yield b"event: done\ndata: \n\n"


async def console_text(run_id: uuid.UUID) -> AsyncIterator[bytes]:
    """Plain-text console stream, raw bytes as they land, no framing.

    Ends when the run's row is terminal and the log has been drained, same
    settling rule as ``console_sse``.
    """
    async for chunk in _tail_chunks(run_id):
        yield chunk


__all__ = ["LOG_POLL_INTERVAL", "console_sse", "console_text", "sse_frame"]
