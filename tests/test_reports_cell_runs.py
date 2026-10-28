"""Report cell runs: `extract_cells`'s fence grammar, the sidecar carry-over
rule, and the run lifecycle over the api's HTTP surface: the api inserts the run
row and its `cell_run` job, a `serving_worker` runs the cells through the process
runtime (end to end, stop, clear, supersede, restart, replicas), the reaper settles
a run whose worker went silent, and authorization.
"""

import asyncio
import hashlib
import sys
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes.reports import router as reports_router
from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.models import (
    Job,
    Project,
    ProjectRole,
    ReportCellRun,
    ReportRunStatus,
)
from pypsa_app.backend.schemas.exec import ExecProject, ProjectNetworkInfo
from pypsa_app.backend.services.agent.turn_log import MemoryTurnLog
from pypsa_app.backend.services.projects.project import delete_project_cascade
from pypsa_app.backend.services.reports import cell_runs as report_runs
from pypsa_app.backend.services.reports import report as report_service
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.tasks import reaper
from pypsa_app.backend.workdir.paths import (
    project_dir,
    read_report_outputs,
    report_outputs_path,
    write_report_file,
)
from runner.calls.runtime import ProcessRuntime
from tests.helpers.streaming_asgi import StreamingASGITransport
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    anonymous,
    authenticate_as,
    editor_access,
)
from tests.helpers.waiting import async_wait_for
from tests.helpers.worker import serving_worker

PRINT_CELL = "print('hi')"
EXPR_CELL = "1 + 1"
EXPR_CELL_2 = "2 + 2"
FAIL_CELL = "1 / 0"
LONG_SLEEP_CELL = "import time\ntime.sleep(30)"


def _hash(code: str) -> str:
    return hashlib.sha256(code.removesuffix("\n").encode()).hexdigest()


def _fence(code: str) -> str:
    return f"```{{python}}\n{code}\n```"


def _doc(*bodies: str) -> str:
    return "\n\n".join(_fence(b) for b in bodies)


# ---------------------------------------------------------------------------
# extract_cells
# ---------------------------------------------------------------------------


def test_extract_cells_backtick_fence() -> None:
    cells = report_runs.extract_cells(_doc(PRINT_CELL))
    assert cells == [{"index": 0, "hash": _hash(PRINT_CELL), "code": PRINT_CELL}]


def test_extract_cells_tilde_fence() -> None:
    doc = f"~~~{{python}}\n{PRINT_CELL}\n~~~"
    cells = report_runs.extract_cells(doc)
    assert cells == [{"index": 0, "hash": _hash(PRINT_CELL), "code": PRINT_CELL}]


def test_extract_cells_info_string_tail_ignored() -> None:
    doc = f"```{{python}} noqa: extra tail\n{PRINT_CELL}\n```"
    cells = report_runs.extract_cells(doc)
    assert len(cells) == 1
    assert cells[0]["code"] == PRINT_CELL


def test_extract_cells_plain_python_fence_skipped() -> None:
    doc = f"```python\n{PRINT_CELL}\n```"
    assert report_runs.extract_cells(doc) == []


def test_extract_cells_unclosed_fence_runs_to_eof() -> None:
    doc = f"```{{python}}\n{PRINT_CELL}"
    cells = report_runs.extract_cells(doc)
    assert cells == [{"index": 0, "hash": _hash(PRINT_CELL), "code": PRINT_CELL}]


def test_extract_cells_hash_strips_only_one_trailing_newline() -> None:
    # Two blank lines before the closer leave `code` with *two* trailing
    # newlines; the hash rule (shared with Task 6's frontend) strips only
    # one, so the hash is of the code with a single newline left on --
    # `_hash` itself also strips one, so comparing against `_hash(x)` would
    # double-strip and hide the bug this test exists to catch.
    doc = f"```{{python}}\n{PRINT_CELL}\n\n\n```"
    cells = report_runs.extract_cells(doc)
    assert cells[0]["code"] == PRINT_CELL + "\n\n"
    assert cells[0]["hash"] == hashlib.sha256((PRINT_CELL + "\n").encode()).hexdigest()


def test_extract_cells_multiple_cells_in_order() -> None:
    doc = _doc(PRINT_CELL, EXPR_CELL)
    cells = report_runs.extract_cells(doc)
    assert [c["index"] for c in cells] == [0, 1]
    assert cells[0]["code"] == PRINT_CELL
    assert cells[1]["code"] == EXPR_CELL


def test_extract_cells_list_nested_fence_is_not_a_cell() -> None:
    # The editor's own serialization of a `{python}` fence nested in a list
    # item, at `@tiptap/markdown`'s default 2-space `indentSize` -- must not
    # extract as a cell, matching the editor's top-level-only rule.
    doc = f"- item\n  ```{{python}}\n  {PRINT_CELL}\n  ```"
    assert report_runs.extract_cells(doc) == []


def test_extract_cells_indented_top_level_fence_is_not_a_cell() -> None:
    # A hand-written fence indented 1-3 spaces, never round-tripped through
    # the editor's serializer -- the accepted edge the opener's column-0-only
    # rule leaves uncovered until the doc is saved from the editor once.
    doc = f" ```{{python}}\n{PRINT_CELL}\n```"
    assert report_runs.extract_cells(doc) == []


# ---------------------------------------------------------------------------
# _carry_over
# ---------------------------------------------------------------------------


def _cell(index: int, code: str) -> dict:
    return {"index": index, "hash": _hash(code), "code": code}


def test_carry_over_duplicate_hashes_match_nth_among_equals() -> None:
    # Two previous cells share a hash with different outputs; two new cells
    # share that same hash. Each new cell should claim the previous entry at
    # its own position, not both claiming the first match.
    previous = {
        "cells": [
            {"hash": _hash(PRINT_CELL), "outputs": ["first"]},
            {"hash": _hash(PRINT_CELL), "outputs": ["second"]},
        ]
    }
    cells = [_cell(0, PRINT_CELL), _cell(1, PRINT_CELL)]

    result = report_runs._carry_over(previous, cells)

    assert [e["outputs"] for e in result] == [["first"], ["second"]]


def test_carry_over_positional_fallback_blocked_by_a_claimed_slot() -> None:
    # position 0's hash match claims prev[1]. position 1 has no hash match,
    # and its own slot (prev[1]) is already claimed, so it must start fresh
    # rather than falling back to the (already-claimed) stale entry there.
    previous = {
        "cells": [
            {"hash": _hash(PRINT_CELL), "outputs": ["A"]},
            {"hash": _hash(EXPR_CELL), "outputs": ["B"]},
        ]
    }
    cells = [_cell(0, EXPR_CELL), _cell(1, FAIL_CELL)]

    result = report_runs._carry_over(previous, cells)

    assert result[0] == {"hash": _hash(EXPR_CELL), "outputs": ["B"]}
    assert result[1] == {"hash": _hash(FAIL_CELL), "outputs": []}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

REPORTS = f"{API_V1_PREFIX}/reports"
SLOW_CELL = "import time\ntime.sleep(1)\nprint('slow')"


@pytest.fixture
def app(app_factory) -> FastAPI:
    app = app_factory(
        (reports_router, REPORTS),
        mode="server",
        agent_exec_python=sys.executable,
        exec_runtime="unsafe-process",
    )
    with new_session() as s:
        authenticate_as(app, admin_user(s))
    return app


def _second_replica() -> FastAPI:
    """Another api process on the same database and data dir."""
    other = FastAPI()
    install_exception_handlers(other)
    other.include_router(reports_router, prefix=REPORTS)
    with new_session() as s:
        authenticate_as(other, admin_user(s))
    return other


def _viewer(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=StreamingASGITransport(app), base_url="http://t", timeout=20
    )


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with _viewer(app) as client:
        yield client


@pytest.fixture
async def worker(app: FastAPI) -> AsyncIterator[None]:
    """A worker serving `cell_run` jobs over the process runtime."""
    async with serving_worker(
        kinds=frozenset({"cell_run"}),
        log=MemoryTurnLog(),
        exec=ProcessRuntime().surface(),
    ):
        yield


@pytest.fixture
def project(db: Session) -> Project:
    return add_project(db, admin_user(db))


def _new_report(db: Session, project: Project, markdown: str) -> uuid.UUID:
    return report_service.create_report(db, editor_access(project), "R", markdown).id


async def _start(
    api: httpx.AsyncClient, report_id: uuid.UUID, **body: object
) -> httpx.Response:
    return await api.post(f"{REPORTS}/{report_id}/run", json=body)


async def _outputs(api: httpx.AsyncClient, report_id: uuid.UUID) -> dict:
    res = await api.get(f"{REPORTS}/{report_id}/outputs")
    assert res.status_code == 200, res.text
    return res.json()


async def _wait_terminal(
    api: httpx.AsyncClient,
    report_id: uuid.UUID,
    *,
    timeout: float = 20,  # noqa: ASYNC109 poll deadline
) -> dict:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        data = await _outputs(api, report_id)
        if data["run"] is not None and data["run"]["state"] != "running":
            return data
        await asyncio.sleep(0.05)
    msg = "run never reached a terminal state"
    raise AssertionError(msg)


def _rows(report_id: uuid.UUID) -> list[ReportCellRun]:
    with new_session() as s:
        rows = list(
            s.scalars(
                select(ReportCellRun)
                .where(ReportCellRun.report_id == report_id)
                .order_by(ReportCellRun.created_at)
            )
        )
        s.expunge_all()
    return rows


def _statuses(report_id: uuid.UUID) -> list[ReportRunStatus]:
    return [r.status for r in _rows(report_id)]


def _job_of(run_id: uuid.UUID) -> Job:
    with new_session() as s:
        job = s.scalars(
            select(Job).where(Job.kind == "cell_run", Job.ref_id == run_id)
        ).one()
        s.expunge(job)
    return job


def _jobs_done(report_id: uuid.UUID) -> list[bool]:
    return [_job_of(r.id).done_at is not None for r in _rows(report_id)]


async def _wait(predicate, message: str, timeout: float = 15):  # noqa: ASYNC109 poll deadline
    return await async_wait_for(
        lambda: predicate() or None, timeout=timeout, interval=0.02, message=message
    )


async def _running_cell(report_id: uuid.UUID) -> None:
    """Wait until the worker's driver reported the first cell started."""
    await _wait(
        lambda: _rows(report_id)[0].current == 0, "the run never started a cell"
    )


# ---------------------------------------------------------------------------
# Runs end to end over the worker
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("worker")
async def test_a_run_completes_and_the_outputs_match_the_sidecar_on_disk(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    markdown = _doc(PRINT_CELL, EXPR_CELL)
    report_id = _new_report(db, project, markdown)

    start = await _start(api, report_id)
    assert start.status_code == 202, start.text
    assert start.json()["state"] == "running"

    outputs = await _wait_terminal(api, report_id)
    assert outputs["run"]["state"] == "done"
    assert outputs["run"]["total"] == 2
    assert outputs["run"]["index"] == 2

    on_disk = read_report_outputs(project, report_id)
    assert on_disk is not None
    assert set(on_disk) == {"cells"}
    assert on_disk["cells"] == outputs["cells"]
    expected = report_runs.extract_cells(markdown)
    assert [c["hash"] for c in outputs["cells"]] == [c["hash"] for c in expected]
    assert all(c["outputs"] for c in outputs["cells"])
    assert _jobs_done(report_id) == [True]


@pytest.mark.usefixtures("worker")
async def test_upto_runs_a_prefix_and_keeps_the_rest_stale(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(PRINT_CELL, EXPR_CELL))

    await _start(api, report_id)
    first = await _wait_terminal(api, report_id)
    assert first["run"]["state"] == "done"
    previous_cell2 = first["cells"][1]

    second = await _start(api, report_id, upto=0)
    assert second.status_code == 202
    outputs = await _wait_terminal(api, report_id)

    assert outputs["run"]["total"] == 1
    assert outputs["cells"][1] == previous_cell2


@pytest.mark.usefixtures("worker")
async def test_a_failing_middle_cell_keeps_later_cells_stale(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(PRINT_CELL, EXPR_CELL, EXPR_CELL_2))

    await _start(api, report_id)
    baseline = await _wait_terminal(api, report_id)
    assert baseline["run"]["state"] == "done"
    baseline_cell3 = baseline["cells"][2]
    assert baseline_cell3["outputs"]

    write_report_file(project, report_id, _doc(PRINT_CELL, FAIL_CELL, EXPR_CELL_2))
    await _start(api, report_id)
    outputs = await _wait_terminal(api, report_id)

    assert outputs["run"]["state"] == "error"
    assert outputs["cells"][2] == baseline_cell3


@pytest.mark.usefixtures("worker")
async def test_report_run_timeout_override_ends_timeout(
    api: httpx.AsyncClient,
    db: Session,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings_module.settings, "report_run_timeout", 1)
    report_id = _new_report(db, project, _doc(LONG_SLEEP_CELL))

    await _start(api, report_id)
    outputs = await _wait_terminal(api, report_id, timeout=40)

    assert outputs["run"]["state"] == "timeout"


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


async def test_start_run_with_no_cells_is_422(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, "just prose\n")

    assert (await _start(api, report_id)).status_code == 422
    assert _rows(report_id) == []


async def test_start_run_with_out_of_range_upto_is_422(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(PRINT_CELL, EXPR_CELL))

    assert (await _start(api, report_id, upto=2)).status_code == 422
    assert _rows(report_id) == []


async def test_start_run_is_503_when_exec_is_disabled(
    api: httpx.AsyncClient,
    db: Session,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(report_runs, "exec_payload", lambda: None)
    report_id = _new_report(db, project, _doc(PRINT_CELL))

    assert (await _start(api, report_id)).status_code == 503
    assert _rows(report_id) == []


# ---------------------------------------------------------------------------
# Starting: the row, its job and the sidecar
# ---------------------------------------------------------------------------


async def test_start_inserts_the_running_row_and_its_open_job(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(PRINT_CELL))

    start = await _start(api, report_id)

    assert start.status_code == 202, start.text
    (row,) = _rows(report_id)
    assert row.status == ReportRunStatus.RUNNING
    job = _job_of(row.id)
    assert (job.done_at, job.group_key) == (None, f"report:{report_id}")


async def test_start_seeds_the_sidecar_to_the_documents_full_length(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(PRINT_CELL, EXPR_CELL, EXPR_CELL_2))

    start = await _start(api, report_id, upto=0)

    assert start.status_code == 202, start.text
    data = read_report_outputs(project, report_id)
    assert data is not None
    assert len(data["cells"]) == 3


async def test_two_concurrent_starts_leave_exactly_one_running_row(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(PRINT_CELL))

    responses = await asyncio.gather(
        _start(api, report_id), _start(api, report_id), _start(api, report_id)
    )

    assert {r.status_code for r in responses} <= {202, 409}
    assert 202 in {r.status_code for r in responses}
    assert _statuses(report_id).count(ReportRunStatus.RUNNING) == 1
    assert len(_rows(report_id)) <= 2


async def test_a_second_start_supersedes_the_first_and_an_unclaimed_job_closes(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(PRINT_CELL))

    assert (await _start(api, report_id)).status_code == 202
    assert (await _start(api, report_id)).status_code == 202

    rows = _rows(report_id)
    assert sorted(r.status.value for r in rows) == ["running", "superseded"]
    done = {r.status: _job_of(r.id).done_at is not None for r in rows}
    assert done == {ReportRunStatus.SUPERSEDED: True, ReportRunStatus.RUNNING: False}


# ---------------------------------------------------------------------------
# Lifecycle over a worker
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("worker")
async def test_started_events_record_the_running_cell(
    api: httpx.AsyncClient, db: Session, project: Project, tmp_path: Path
) -> None:
    # The first cell holds until the test opens the gate, so the read below
    # cannot race the cell finishing.
    gate = tmp_path / "gate"
    held_cell = (
        "import pathlib, time\n"
        f"while not pathlib.Path({str(gate)!r}).exists():\n"
        "    time.sleep(0.02)\n"
        "print('slow')"
    )
    report_id = _new_report(db, project, _doc(held_cell, EXPR_CELL))

    await _start(api, report_id)
    await _running_cell(report_id)
    outputs = await _outputs(api, report_id)
    assert outputs["run"]["current"] == 0
    assert outputs["run"]["index"] == 0
    gate.touch()

    final = await _wait_terminal(api, report_id)
    assert final["run"]["state"] == "done"
    assert final["run"]["index"] == 2
    assert final["cells"][0]["outputs"] == [
        {"output_type": "stream", "name": "stdout", "text": "slow\n"}
    ]


@pytest.mark.usefixtures("worker")
async def test_a_second_start_supersedes_a_running_run_and_its_worker_lets_go(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(SLOW_CELL))
    await _start(api, report_id)
    await _running_cell(report_id)
    (first,) = _rows(report_id)

    assert (await _start(api, report_id)).status_code == 202

    assert sorted(s.value for s in _statuses(report_id)) == ["running", "superseded"]
    # The first run's worker sees the flag and ends, whatever its cell was doing.
    await _wait(lambda: _job_of(first.id).done_at is not None, "the old job to end")
    final = await _wait_terminal(api, report_id)
    assert final["run"]["state"] == "done"
    assert _statuses(report_id) == [ReportRunStatus.SUPERSEDED, ReportRunStatus.DONE]


@pytest.mark.usefixtures("worker")
async def test_stop_mid_run_flags_the_job_and_the_worker_settles_it_stopped(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(LONG_SLEEP_CELL))
    await _start(api, report_id)
    await _running_cell(report_id)

    stop = await api.post(f"{REPORTS}/{report_id}/run/stop")

    assert stop.status_code == 200, stop.text
    assert stop.json()["run"]["state"] == "running"
    assert stop.json()["run"]["cancelling"] is True
    final = await _wait_terminal(api, report_id)
    assert final["run"]["state"] == "stopped"
    assert _statuses(report_id) == [ReportRunStatus.STOPPED]
    assert _jobs_done(report_id) == [True]


async def test_stop_of_a_run_no_worker_claimed_settles_it_at_once(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(PRINT_CELL))
    await _start(api, report_id)

    stop = await api.post(f"{REPORTS}/{report_id}/run/stop")

    assert stop.status_code == 200, stop.text
    assert stop.json()["run"]["state"] == "stopped"
    assert _statuses(report_id) == [ReportRunStatus.STOPPED]
    assert _jobs_done(report_id) == [True]


async def test_stop_with_nothing_running_is_a_noop(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(PRINT_CELL))

    res = await api.post(f"{REPORTS}/{report_id}/run/stop")

    assert res.status_code == 200, res.text
    assert res.json() == {"run": None, "cells": []}


@pytest.mark.usefixtures("worker")
async def test_clear_mid_run_empties_the_outputs_and_the_worker_lets_go(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(LONG_SLEEP_CELL))
    await _start(api, report_id)
    await _running_cell(report_id)
    (run,) = _rows(report_id)

    res = await api.delete(f"{REPORTS}/{report_id}/outputs")

    assert res.status_code == 200, res.text
    assert await _outputs(api, report_id) == {"run": None, "cells": []}
    await _wait(lambda: _job_of(run.id).done_at is not None, "the job to end")
    assert _rows(report_id) == []
    assert not report_outputs_path(project, report_id).exists()


@pytest.mark.usefixtures("worker")
async def test_deleting_the_report_mid_run_ends_the_job_and_recreates_no_sidecar(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(SLOW_CELL))
    await _start(api, report_id)
    await _running_cell(report_id)
    (run,) = _rows(report_id)

    res = await api.delete(f"{REPORTS}/{report_id}")

    assert res.status_code == 200, res.text
    await _wait(lambda: _job_of(run.id).done_at is not None, "the job to end")
    assert _rows(report_id) == []
    assert not report_outputs_path(project, report_id).exists()


@pytest.mark.usefixtures("worker")
async def test_deleting_the_project_mid_run_ends_the_job_and_recreates_no_workdir(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(SLOW_CELL))
    workdir = project_dir(project)
    await _start(api, report_id)
    await _running_cell(report_id)
    (run,) = _rows(report_id)

    await delete_project_cascade(db, editor_access(project, role=ProjectRole.OWNER))

    await _wait(lambda: _job_of(run.id).done_at is not None, "the job to end")
    assert not workdir.exists()


# ---------------------------------------------------------------------------
# Reaping
# ---------------------------------------------------------------------------


def _age(
    report_id: uuid.UUID, *, lease_left: int | None = None, created: int | None = None
) -> None:
    with new_session() as s:
        if lease_left is not None:
            for run in _rows(report_id):
                s.execute(
                    update(Job)
                    .where(Job.kind == "cell_run", Job.ref_id == run.id)
                    .values(lease_until=db_now(timedelta(seconds=lease_left)))
                )
        if created is not None:
            s.execute(
                update(ReportCellRun)
                .where(ReportCellRun.report_id == report_id)
                .values(created_at=db_now(-timedelta(seconds=created)))
            )
        s.commit()


async def test_a_silent_worker_is_reaped_to_error_once_its_job_lease_has_lapsed(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(PRINT_CELL))
    await _start(api, report_id)

    # Unclaimed, or a live lease: left alone.
    assert reaper.reap().report_runs == 0
    _age(report_id, lease_left=25)
    assert reaper.reap().report_runs == 0
    assert _statuses(report_id) == [ReportRunStatus.RUNNING]

    _age(report_id, lease_left=-10)
    assert reaper.reap().report_runs == 1

    outputs = await _outputs(api, report_id)
    assert outputs["run"]["state"] == "error"
    assert outputs["run"]["reason"] == "The execution host stopped reporting this run"
    assert _jobs_done(report_id) == [True]


async def test_a_run_past_the_backstop_times_out_despite_a_live_lease(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(PRINT_CELL))
    await _start(api, report_id)
    _age(report_id, lease_left=25)
    backstop = (
        settings_module.settings.report_run_job_timeout
        + int(report_runs.REPORT_RUN_BACKSTOP_SLACK.total_seconds())
        + 5
    )
    _age(report_id, created=backstop)

    assert reaper.reap().report_runs == 1

    outputs = await _outputs(api, report_id)
    assert outputs["run"]["state"] == "timeout"
    assert outputs["run"]["reason"] == "The run exceeded its time limit"
    assert _jobs_done(report_id) == [True]


# ---------------------------------------------------------------------------
# Restart and replicas
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("worker")
async def test_a_run_survives_the_api_restarting_under_it(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(SLOW_CELL))
    await _start(api, report_id)
    await _running_cell(report_id)

    # App A is gone, the worker keeps going and app B on the same database reads it.
    async with _viewer(_second_replica()) as on_b:
        outputs = await _wait_terminal(on_b, report_id)

    assert outputs["run"]["state"] == "done"
    assert outputs["cells"][0]["outputs"] == [
        {"output_type": "stream", "name": "stdout", "text": "slow\n"}
    ]


@pytest.mark.usefixtures("worker")
async def test_a_run_started_on_one_replica_is_stopped_from_the_other(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(LONG_SLEEP_CELL))
    await _start(api, report_id)
    await _running_cell(report_id)

    async with _viewer(_second_replica()) as on_b:
        stop = await on_b.post(f"{REPORTS}/{report_id}/run/stop")
        assert stop.status_code == 200
        final = await _wait_terminal(on_b, report_id)

    assert final["run"]["state"] == "stopped"
    assert _statuses(report_id) == [ReportRunStatus.STOPPED]


async def test_a_run_started_on_one_replica_is_superseded_from_the_other(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(PRINT_CELL))
    await _start(api, report_id)

    async with _viewer(_second_replica()) as on_b:
        assert (await _start(on_b, report_id)).status_code == 202

    assert _statuses(report_id).count(ReportRunStatus.RUNNING) == 1
    assert ReportRunStatus.SUPERSEDED in _statuses(report_id)


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------


@pytest.fixture
def client(app: FastAPI):
    with TestClient(app) as c:
        yield c


def create(client: TestClient, project: Project, **body) -> dict:
    res = client.post(
        f"{REPORTS}/",
        json={"name": "Overview", "project_id": str(project.id), **body},
    )
    assert res.status_code == 201, res.text
    return res.json()


def test_a_viewer_reads_outputs_but_cannot_run_stop_or_clear(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    report = create(client, project, markdown=_doc(PRINT_CELL))

    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    assert client.get(f"{REPORTS}/{report['id']}/outputs").status_code == 200
    assert client.post(f"{REPORTS}/{report['id']}/run", json={}).status_code == 403
    assert client.post(f"{REPORTS}/{report['id']}/run/stop").status_code == 403
    assert client.delete(f"{REPORTS}/{report['id']}/outputs").status_code == 403


def test_anonymous_is_401_and_unknown_report_is_404(
    app: FastAPI, client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown=_doc(PRINT_CELL))

    anonymous(app)
    assert client.get(f"{REPORTS}/{report['id']}/outputs").status_code == 401

    authenticate_as(app, admin_user(db))
    assert client.get(f"{REPORTS}/{uuid.uuid4()}/outputs").status_code == 404


def test_a_non_member_gets_404_on_every_run_endpoint(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    report = create(client, project, markdown=_doc(PRINT_CELL))

    # No membership row at all on the project, unlike the viewer case above.
    authenticate_as(app, add_user(db))

    assert client.get(f"{REPORTS}/{report['id']}/outputs").status_code == 404
    assert client.post(f"{REPORTS}/{report['id']}/run", json={}).status_code == 404
    assert client.post(f"{REPORTS}/{report['id']}/run/stop").status_code == 404
    assert client.delete(f"{REPORTS}/{report['id']}/outputs").status_code == 404


def test_exec_project_policy_joins_workdir_and_path_and_resolves_nothing(
    tmp_path: Path,
) -> None:
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    project = ExecProject(
        project_id="p",
        workdir=str(link / "work"),
        networks=[ProjectNetworkInfo(path="results/base.record", name="base")],
    )

    policy = project.policy(workdir_readonly=True)

    assert policy.readonly_paths == (f"{link}/work/results/base.record",)
    assert policy.workdir_readonly is True
