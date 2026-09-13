"""Unit tests for ``services/run_logs.py``'s two console-tail generators.

Driven directly against a run row in the test database (the spec's seam for
this module) and the on-disk console log ``services/run_storage.py`` reads,
no HTTP layer involved — the route wrapper is Task 5's concern.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, Run, RunStatus, User
from pypsa_app.backend.services import run_logs, run_storage

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def app(app_factory) -> FastAPI:
    """A migrated database plus the admin user; no HTTP router needed."""
    return app_factory()


def _run(db: Session, *, status: RunStatus) -> Run:
    user = db.scalar(select(User).where(User.username == "system"))
    project = Project(user_id=user.id, name="p")
    db.add(project)
    db.flush()
    run = Run(
        id=uuid.uuid4(),
        user_id=user.id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=status,
    )
    db.add(run)
    db.commit()
    return run


def _flip_terminal(run_id: uuid.UUID, status: RunStatus) -> None:
    with new_session() as db:
        row = db.get(Run, run_id)
        row.status = status
        db.commit()


def test_sse_frame_formats_one_data_line_per_message() -> None:
    assert run_logs.sse_frame("hello") == b"data: hello\n\n"


async def test_console_sse_yields_one_frame_per_line_and_ends_with_done(
    db: Session,
) -> None:
    run = _run(db, status=RunStatus.COMPLETED)
    run_storage.append_console(run.id, "line one\nline two\n")

    frames = [frame async for frame in run_logs.console_sse(run.id)]

    assert frames == [
        run_logs.sse_frame("line one"),
        run_logs.sse_frame("line two"),
        b"event: done\ndata: \n\n",
    ]


async def test_console_sse_flushes_a_trailing_partial_line_at_the_end(
    db: Session,
) -> None:
    run = _run(db, status=RunStatus.COMPLETED)
    run_storage.append_console(run.id, "line one\nno newline here")

    frames = [frame async for frame in run_logs.console_sse(run.id)]

    assert frames == [
        run_logs.sse_frame("line one"),
        run_logs.sse_frame("no newline here"),
        b"event: done\ndata: \n\n",
    ]


async def test_console_sse_delivers_a_line_written_after_the_first_empty_read(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A line that lands only after a RUNNING row has already polled empty
    once is still delivered, once the row turns terminal."""
    run = _run(db, status=RunStatus.RUNNING)
    monkeypatch.setattr(run_logs, "LOG_POLL_INTERVAL", 0.01)

    async def _mutate() -> None:
        await asyncio.sleep(0.05)
        run_storage.append_console(run.id, "late line\n")
        await asyncio.to_thread(_flip_terminal, run.id, RunStatus.COMPLETED)

    task = asyncio.create_task(_mutate())
    frames = [frame async for frame in run_logs.console_sse(run.id)]
    await task

    assert frames == [
        run_logs.sse_frame("late line"),
        b"event: done\ndata: \n\n",
    ]


async def test_console_text_drains_a_multi_chunk_backlog_found_at_the_terminal_check(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The production race this guards: the flow's last append and its
    terminal commit can land in the gap between an empty read and the
    terminal check that follows it. However large that trailing backlog
    turns out to be once discovered, every byte of it must still reach the
    caller before the stream ends — not just one chunk's worth."""
    run = _run(db, status=RunStatus.RUNNING)
    monkeypatch.setattr(run_logs, "_CHUNK_SIZE", 8)
    backlog = b"0123456789ABCDEFGHIJ"  # 20 bytes: more than two 8-byte chunks
    real_row_terminal = run_logs._row_terminal
    appended = False

    def _row_terminal_with_late_backlog(run_id: uuid.UUID) -> bool:
        # Simulates the flow appending its final output and committing the
        # terminal status in the narrow window between the tail loop's empty
        # read and this very status check.
        nonlocal appended
        if not appended:
            appended = True
            run_storage.append_console(run_id, backlog.decode())
            _flip_terminal(run_id, RunStatus.COMPLETED)
        return real_row_terminal(run_id)

    monkeypatch.setattr(run_logs, "_row_terminal", _row_terminal_with_late_backlog)

    chunks = [chunk async for chunk in run_logs.console_text(run.id)]

    assert b"".join(chunks) == backlog


async def test_console_text_streams_bytes_incrementally_and_stops_on_terminal(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, status=RunStatus.RUNNING)
    monkeypatch.setattr(run_logs, "LOG_POLL_INTERVAL", 0.01)
    run_storage.append_console(run.id, "first\n")

    async def _mutate() -> None:
        await asyncio.sleep(0.05)
        run_storage.append_console(run.id, "second\n")
        await asyncio.sleep(0.05)
        await asyncio.to_thread(_flip_terminal, run.id, RunStatus.COMPLETED)

    task = asyncio.create_task(_mutate())
    chunks = [chunk async for chunk in run_logs.console_text(run.id)]
    await task

    assert b"".join(chunks) == b"first\nsecond\n"
    assert len(chunks) >= 2
