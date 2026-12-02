"""Unit tests for ``services/runs/logs.py``'s two console-tail generators.

Driven directly against a run row in the test database (the spec's seam for
this module) and the on-disk console log ``services/runs/storage.py`` reads,
no HTTP layer involved — the route wrapper is Task 5's concern.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, Run, RunStatus
from pypsa_app.backend.schemas.run import ConsoleLine
from pypsa_app.backend.services.runs import logs, storage
from tests.support.log_polls import LogPolls

if TYPE_CHECKING:
    import pytest
    from sqlalchemy.orm import Session


def _run(db: Session, *, status: RunStatus) -> Run:
    project = Project(name="p")
    db.add(project)
    db.flush()
    run = Run(
        id=uuid.uuid4(),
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
    assert logs.sse_frame("hello") == b"data: hello\n\n"


async def test_console_sse_yields_one_frame_per_line_and_ends_with_done(
    db: Session,
) -> None:
    run = _run(db, status=RunStatus.COMPLETED)
    storage.append_console(run.id, "line one\nline two\n")

    frames = [frame async for frame in logs.console_sse(run.id)]

    assert frames == [
        logs.sse_frame(
            ConsoleLine(n=1, text="line one", job=None, error=False).model_dump_json()
        ),
        logs.sse_frame(
            ConsoleLine(n=2, text="line two", job=None, error=False).model_dump_json()
        ),
        b"event: done\ndata: \n\n",
    ]


async def test_console_sse_flushes_a_trailing_partial_line_at_the_end(
    db: Session,
) -> None:
    run = _run(db, status=RunStatus.COMPLETED)
    storage.append_console(run.id, "line one\nno newline here")

    frames = [frame async for frame in logs.console_sse(run.id)]

    assert frames == [
        logs.sse_frame(
            ConsoleLine(n=1, text="line one", job=None, error=False).model_dump_json()
        ),
        logs.sse_frame(
            ConsoleLine(
                n=2, text="no newline here", job=None, error=False
            ).model_dump_json()
        ),
        b"event: done\ndata: \n\n",
    ]


async def test_console_sse_delivers_a_line_written_after_the_first_empty_read(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A line that lands only after a RUNNING row has already polled empty
    once is still delivered, once the row turns terminal."""
    run = _run(db, status=RunStatus.RUNNING)
    monkeypatch.setattr(logs, "LOG_POLL_INTERVAL", 0.01)
    polls = LogPolls(monkeypatch)

    async def _mutate() -> None:
        await polls.until(1)
        storage.append_console(run.id, "late line\n")
        await asyncio.to_thread(_flip_terminal, run.id, RunStatus.COMPLETED)

    task = asyncio.create_task(_mutate())
    frames = [frame async for frame in logs.console_sse(run.id)]
    await task

    assert frames == [
        logs.sse_frame(
            ConsoleLine(n=1, text="late line", job=None, error=False).model_dump_json()
        ),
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
    monkeypatch.setattr(logs, "_CHUNK_SIZE", 8)
    backlog = b"0123456789ABCDEFGHIJ"  # 20 bytes: more than two 8-byte chunks
    appended = False

    def _late_backlog(run_id: uuid.UUID) -> None:
        # Simulates the flow appending its final output and committing the
        # terminal status in the narrow window between the tail loop's empty
        # read and this very status check.
        nonlocal appended
        if not appended:
            appended = True
            storage.append_console(run_id, backlog.decode())
            _flip_terminal(run_id, RunStatus.COMPLETED)

    LogPolls(monkeypatch, before=_late_backlog)

    chunks = [chunk async for chunk in logs.console_text(run.id)]

    assert b"".join(chunks) == backlog


async def test_console_text_streams_bytes_incrementally_and_stops_on_terminal(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, status=RunStatus.RUNNING)
    monkeypatch.setattr(logs, "LOG_POLL_INTERVAL", 0.01)
    polls = LogPolls(monkeypatch)
    storage.append_console(run.id, "first\n")

    async def _mutate() -> None:
        await polls.until(1)
        storage.append_console(run.id, "second\n")
        await polls.until(2)
        await asyncio.to_thread(_flip_terminal, run.id, RunStatus.COMPLETED)

    task = asyncio.create_task(_mutate())
    chunks = [chunk async for chunk in logs.console_text(run.id)]
    await task

    assert b"".join(chunks) == b"first\nsecond\n"
    assert len(chunks) >= 2


# --- block grammar -------------------------------------------------------

CONSOLE = """\
Building DAG of jobs...
rule solve:
    input: a.nc
    jobid: 3
    reason: Missing output files
Job 3: solving
Error in rule build:
    jobid: 4
    message: boom
plain
rule orphan:
    input: x
done here
Finished jobid: 3 (Rule: solve)
  indented but outside a block
"""

EXPECTED = [
    (1, "Building DAG of jobs...", None, False),
    (2, "rule solve:", 3, False),
    (3, "    input: a.nc", 3, False),
    (4, "    jobid: 3", 3, False),
    (5, "    reason: Missing output files", 3, False),
    (6, "Job 3: solving", 3, False),
    (7, "Error in rule build:", 4, True),
    (8, "    jobid: 4", 4, True),
    (9, "    message: boom", 4, True),
    (10, "plain", None, False),
    (11, "rule orphan:", None, False),
    (12, "    input: x", None, False),
    (13, "done here", None, False),
    (14, "Finished jobid: 3 (Rule: solve)", 3, False),
    (15, "  indented but outside a block", None, False),
]


def _tuples(lines: list[ConsoleLine]) -> list[tuple]:
    return [(line.n, line.text, line.job, line.error) for line in lines]


def test_line_tagger_tags_blocks_job_lines_and_untagged_lines() -> None:
    tagger = logs.LineTagger()
    out = []
    for line in CONSOLE.splitlines():
        out += tagger.feed(line)
    out += tagger.flush()

    assert _tuples(out) == EXPECTED


def test_line_tagger_holds_block_lines_until_jobid_and_flushes_an_open_block() -> None:
    tagger = logs.LineTagger()

    assert tagger.feed("rule a:") == []
    assert tagger.feed("    input: x") == []
    released = tagger.feed("    jobid: 9")
    assert [(x.n, x.job) for x in released] == [(1, 9), (2, 9), (3, 9)]
    assert [(x.n, x.job) for x in tagger.feed("    more")] == [(4, 9)]
    assert tagger.feed("localrule b:") == []
    assert [(x.n, x.job, x.error) for x in tagger.flush()] == [(5, None, False)]


async def test_console_json_matches_the_fixture(db: Session) -> None:
    run = _run(db, status=RunStatus.COMPLETED)
    storage.append_console(run.id, CONSOLE)

    assert _tuples(await logs.console_json(run.id)) == EXPECTED


async def test_console_json_tags_a_block_split_across_read_chunks(db: Session) -> None:
    run = _run(db, status=RunStatus.COMPLETED)
    body = "    input: " + "x" * 80 + "\n"
    count = logs._CHUNK_SIZE // len(body) + 10  # the block spans two read chunks
    storage.append_console(run.id, "rule a:\n" + body * count + "    jobid: 3\n")

    lines = await logs.console_json(run.id)

    assert len(lines) == count + 2
    assert {line.job for line in lines} == {3}
    assert [line.n for line in lines] == list(range(1, count + 3))


async def test_console_sse_frames_parse_to_the_same_objects(db: Session) -> None:
    run = _run(db, status=RunStatus.COMPLETED)
    storage.append_console(run.id, CONSOLE)

    frames = [frame async for frame in logs.console_sse(run.id)]

    assert frames[-1] == b"event: done\ndata: \n\n"
    parsed = [
        ConsoleLine.model_validate(json.loads(f.decode().removeprefix("data: ")))
        for f in frames[:-1]
    ]
    assert _tuples(parsed) == EXPECTED


def test_console_lines_filters_by_job_then_keeps_the_tail(db: Session) -> None:
    run = _run(db, status=RunStatus.COMPLETED)
    storage.append_console(run.id, CONSOLE)

    assert _tuples(logs.console_lines(run.id)) == EXPECTED
    assert [line.n for line in logs.console_lines(run.id, job=3)] == [2, 3, 4, 5, 6, 14]
    assert [line.n for line in logs.console_lines(run.id, job=3, tail=2)] == [6, 14]
    assert [line.n for line in logs.console_lines(run.id, tail=1)] == [15]
    assert logs.console_lines(run.id, job=99) == []


def test_console_lines_of_a_run_without_a_log_is_empty(db: Session) -> None:
    run = _run(db, status=RunStatus.RUNNING)

    assert logs.console_lines(run.id, job=1) == []
