"""Report cell runs: the run lifecycle over the api's HTTP surface.

The api inserts the run
row and its `cell_run` job, a `serving_worker` runs the cells through the process
runtime (end to end, stop, clear, supersede, restart, replicas), the reaper settles
a run whose worker went silent, and authorization.
"""

import asyncio
import sys
import uuid
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import APIRouter, FastAPI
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
    Report,
    ReportCell,
    ReportCellRun,
    ReportRunStatus,
)
from pypsa_app.backend.schemas.exec import ExecProject, ProjectNetworkInfo
from pypsa_app.backend.services.agent.session_log import MemorySessionLog
from pypsa_app.backend.services.projects.delete import delete_project
from pypsa_app.backend.services.reports import cells, runs
from pypsa_app.backend.services.reports import document as report_service
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker import reaper
from runner.calls.runtime import ProcessRuntime
from tests.support.reports import EXEC, doc
from tests.support.settings import settings_override
from tests.support.streaming_asgi import StreamingASGITransport
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    anonymous,
    authenticate_as,
    editor_access,
)
from tests.support.waiting import async_wait_for
from tests.support.worker import serving_worker

PRINT_CELL = "print('hi')"
EXPR_CELL = "1 + 1"
EXPR_CELL_2 = "2 + 2"
FAIL_CELL = "1 / 0"
LONG_SLEEP_CELL = "import time\ntime.sleep(30)"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

REPORTS = f"{API_V1_PREFIX}/reports"
SLOW_CELL = "import time\ntime.sleep(1)\nprint('slow')"


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Applied on both database legs, so `db`-only tests run in this mode too."""
    return {
        "mode": "server",
        "agent_exec_python": sys.executable,
        "exec_runtime": "unsafe-process",
    }


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((reports_router, REPORTS),)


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
        log=MemorySessionLog(),
        exec=ProcessRuntime().surface(),
    ):
        yield


@pytest.fixture
def project(db: Session) -> Project:
    project = add_project(db, admin_user(db))
    project_dir(project).mkdir(parents=True, exist_ok=True)
    return project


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


async def _terminal_outputs(
    api: httpx.AsyncClient,
    report_id: uuid.UUID,
    *,
    timeout: float = 20,  # noqa: ASYNC109 poll deadline
) -> dict:
    async def _terminal() -> dict | None:
        data = await _outputs(api, report_id)
        if data["run"] is not None and data["run"]["state"] != "running":
            return data
        return None

    return await async_wait_for(
        _terminal,
        timeout=timeout,
        interval=0.05,
        message="run never reached a terminal state",
    )


def _cell_rows(report_id: uuid.UUID) -> list[ReportCell]:
    with new_session() as s:
        return list(
            s.scalars(select(ReportCell).where(ReportCell.report_id == report_id))
        )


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


async def _until(predicate, message: str, timeout: float = 15):  # noqa: ASYNC109 poll deadline
    return await async_wait_for(
        lambda: predicate() or None, timeout=timeout, interval=0.02, message=message
    )


async def _running_cell(report_id: uuid.UUID) -> None:
    """Wait until the worker's driver reported the first cell started."""
    await _until(
        lambda: _rows(report_id)[0].current == 0, "the run never started a cell"
    )


# ---------------------------------------------------------------------------
# Runs end to end over the worker
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("worker")
async def test_a_run_completes_and_the_outputs_are_read_back_from_the_rows(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    markdown = doc(PRINT_CELL, EXPR_CELL)
    report_id = _new_report(db, project, markdown)

    start = await _start(api, report_id)
    assert start.status_code == 202, start.text
    assert start.json()["state"] == "running"

    outputs = await _terminal_outputs(api, report_id)
    assert outputs["run"]["state"] == "done"
    assert outputs["run"]["total"] == 2
    assert outputs["run"]["index"] == 2

    with new_session() as s:
        stored = [c.model_dump() for c in cells.read_cells(s, report_id)]
    assert stored == outputs["cells"]
    expected = cells.extract_cells(markdown)
    assert [c["hash"] for c in outputs["cells"]] == [c["hash"] for c in expected]
    assert all(c["outputs"] for c in outputs["cells"])
    assert _jobs_done(report_id) == [True]


@pytest.mark.usefixtures("worker")
async def test_upto_runs_a_prefix_and_keeps_the_rest_stale(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, doc(PRINT_CELL, EXPR_CELL))

    await _start(api, report_id)
    first = await _terminal_outputs(api, report_id)
    assert first["run"]["state"] == "done"
    previous_cell2 = first["cells"][1]

    second = await _start(api, report_id, upto=0)
    assert second.status_code == 202
    outputs = await _terminal_outputs(api, report_id)

    assert outputs["run"]["total"] == 1
    assert outputs["cells"][1] == previous_cell2


@pytest.mark.usefixtures("worker")
async def test_a_failing_middle_cell_keeps_later_cells_stale(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, doc(PRINT_CELL, EXPR_CELL, EXPR_CELL_2))

    await _start(api, report_id)
    baseline = await _terminal_outputs(api, report_id)
    assert baseline["run"]["state"] == "done"
    baseline_cell3 = baseline["cells"][2]
    assert baseline_cell3["outputs"]

    with new_session() as s:
        row = s.get(Report, report_id)
        assert row is not None
        row.markdown = doc(PRINT_CELL, FAIL_CELL, EXPR_CELL_2)
        s.commit()
    await _start(api, report_id)
    outputs = await _terminal_outputs(api, report_id)

    assert outputs["run"]["state"] == "error"
    assert outputs["cells"][2] == baseline_cell3


@pytest.mark.usefixtures("worker")
async def test_report_run_timeout_override_ends_timeout(
    api: httpx.AsyncClient,
    db: Session,
    project: Project,
) -> None:
    settings_override(report_run_timeout=1)
    report_id = _new_report(db, project, doc(LONG_SLEEP_CELL))

    await _start(api, report_id)
    outputs = await _terminal_outputs(api, report_id, timeout=40)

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
    report_id = _new_report(db, project, doc(PRINT_CELL, EXPR_CELL))

    assert (await _start(api, report_id, upto=2)).status_code == 422
    assert _rows(report_id) == []


async def test_start_run_is_503_when_exec_is_disabled(
    api: httpx.AsyncClient,
    db: Session,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runs, "exec_payload", lambda: None)
    report_id = _new_report(db, project, doc(PRINT_CELL))

    assert (await _start(api, report_id)).status_code == 503
    assert _rows(report_id) == []


# ---------------------------------------------------------------------------
# Starting: the row, its job and the cell rows
# ---------------------------------------------------------------------------


async def test_start_inserts_the_running_row_and_its_open_job(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, doc(PRINT_CELL))

    start = await _start(api, report_id)

    assert start.status_code == 202, start.text
    (row,) = _rows(report_id)
    assert row.status == ReportRunStatus.RUNNING
    job = _job_of(row.id)
    assert (job.done_at, job.group_key) == (None, f"report:{report_id}")


async def test_start_seeds_the_cell_rows_to_the_documents_full_length(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, doc(PRINT_CELL, EXPR_CELL, EXPR_CELL_2))

    start = await _start(api, report_id, upto=0)

    assert start.status_code == 202, start.text
    assert len(_cell_rows(report_id)) == 3


async def test_two_concurrent_starts_leave_exactly_one_running_row(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, doc(PRINT_CELL))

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
    report_id = _new_report(db, project, doc(PRINT_CELL))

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
    report_id = _new_report(db, project, doc(held_cell, EXPR_CELL))

    await _start(api, report_id)
    await _running_cell(report_id)
    outputs = await _outputs(api, report_id)
    assert outputs["run"]["current"] == 0
    assert outputs["run"]["index"] == 0
    gate.touch()

    final = await _terminal_outputs(api, report_id)
    assert final["run"]["state"] == "done"
    assert final["run"]["index"] == 2
    assert final["cells"][0]["outputs"] == [
        {"output_type": "stream", "name": "stdout", "text": "slow\n"}
    ]


@pytest.mark.usefixtures("worker")
async def test_a_second_start_supersedes_a_running_run_and_its_worker_lets_go(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, doc(SLOW_CELL))
    await _start(api, report_id)
    await _running_cell(report_id)
    (first,) = _rows(report_id)

    assert (await _start(api, report_id)).status_code == 202

    assert sorted(s.value for s in _statuses(report_id)) == ["running", "superseded"]
    # The first run's worker sees the flag and ends, whatever its cell was doing.
    await _until(lambda: _job_of(first.id).done_at is not None, "the old job to end")
    final = await _terminal_outputs(api, report_id)
    assert final["run"]["state"] == "done"
    assert _statuses(report_id) == [ReportRunStatus.SUPERSEDED, ReportRunStatus.DONE]


@pytest.mark.usefixtures("worker")
async def test_stop_mid_run_flags_the_job_and_the_worker_settles_it_stopped(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, doc(LONG_SLEEP_CELL))
    await _start(api, report_id)
    await _running_cell(report_id)

    stop = await api.post(f"{REPORTS}/{report_id}/run/stop")

    assert stop.status_code == 200, stop.text
    # The worker can settle the row between the stop's commit and its reload.
    run = stop.json()["run"]
    assert run["state"] in {"running", "stopped"}
    assert run["cancelling"] or run["state"] == "stopped"
    final = await _terminal_outputs(api, report_id)
    assert final["run"]["state"] == "stopped"
    assert _statuses(report_id) == [ReportRunStatus.STOPPED]
    assert _jobs_done(report_id) == [True]


async def test_stop_of_a_run_no_worker_claimed_settles_it_at_once(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, doc(PRINT_CELL))
    await _start(api, report_id)

    stop = await api.post(f"{REPORTS}/{report_id}/run/stop")

    assert stop.status_code == 200, stop.text
    assert stop.json()["run"]["state"] == "stopped"
    assert _statuses(report_id) == [ReportRunStatus.STOPPED]
    assert _jobs_done(report_id) == [True]


async def test_stop_with_nothing_running_is_a_noop(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, doc(PRINT_CELL))

    res = await api.post(f"{REPORTS}/{report_id}/run/stop")

    assert res.status_code == 200, res.text
    assert res.json() == {"run": None, "cells": []}


@pytest.mark.usefixtures("worker")
async def test_clear_mid_run_empties_the_outputs_and_the_worker_lets_go(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, doc(LONG_SLEEP_CELL))
    await _start(api, report_id)
    await _running_cell(report_id)
    (run,) = _rows(report_id)

    res = await api.delete(f"{REPORTS}/{report_id}/outputs")

    assert res.status_code == 200, res.text
    assert await _outputs(api, report_id) == {"run": None, "cells": []}
    await _until(lambda: _job_of(run.id).done_at is not None, "the job to end")
    assert _rows(report_id) == []
    assert _cell_rows(report_id) == []


@pytest.mark.usefixtures("worker")
async def test_deleting_the_report_mid_run_ends_the_job_and_leaves_no_cell_rows(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, doc(SLOW_CELL))
    await _start(api, report_id)
    await _running_cell(report_id)
    (run,) = _rows(report_id)

    res = await api.delete(f"{REPORTS}/{report_id}")

    assert res.status_code == 200, res.text
    await _until(lambda: _job_of(run.id).done_at is not None, "the job to end")
    assert _rows(report_id) == []
    assert _cell_rows(report_id) == []


@pytest.mark.usefixtures("worker")
async def test_deleting_the_project_mid_run_ends_the_job_and_recreates_no_workdir(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, doc(SLOW_CELL))
    workdir = project_dir(project)
    await _start(api, report_id)
    await _running_cell(report_id)
    (run,) = _rows(report_id)

    await delete_project(
        db,
        editor_access(project, role=ProjectRole.OWNER),
        add_task=lambda *_a, **_k: None,
    )

    await _until(lambda: _job_of(run.id).done_at is not None, "the job to end")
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
    report_id = _new_report(db, project, doc(PRINT_CELL))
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
    report_id = _new_report(db, project, doc(PRINT_CELL))
    await _start(api, report_id)
    _age(report_id, lease_left=25)
    backstop = (
        settings_module.settings.report_run_job_timeout
        + int(runs.REPORT_RUN_BACKSTOP_SLACK.total_seconds())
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
    report_id = _new_report(db, project, doc(SLOW_CELL))
    await _start(api, report_id)
    await _running_cell(report_id)

    # App A is gone, the worker keeps going and app B on the same database reads it.
    async with _viewer(_second_replica()) as on_b:
        outputs = await _terminal_outputs(on_b, report_id)

    assert outputs["run"]["state"] == "done"
    assert outputs["cells"][0]["outputs"] == [
        {"output_type": "stream", "name": "stdout", "text": "slow\n"}
    ]


@pytest.mark.usefixtures("worker")
async def test_a_run_started_on_one_replica_is_stopped_from_the_other(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, doc(LONG_SLEEP_CELL))
    await _start(api, report_id)
    await _running_cell(report_id)

    async with _viewer(_second_replica()) as on_b:
        stop = await on_b.post(f"{REPORTS}/{report_id}/run/stop")
        assert stop.status_code == 200
        final = await _terminal_outputs(on_b, report_id)

    assert final["run"]["state"] == "stopped"
    assert _statuses(report_id) == [ReportRunStatus.STOPPED]


async def test_a_run_started_on_one_replica_is_superseded_from_the_other(
    api: httpx.AsyncClient, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, doc(PRINT_CELL))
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
    report = create(client, project, markdown=doc(PRINT_CELL))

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
    report = create(client, project, markdown=doc(PRINT_CELL))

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
    report = create(client, project, markdown=doc(PRINT_CELL))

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


def test_the_report_lock_serialises_a_save_against_a_run_start(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run start waits on the report lock, then reads the document the save wrote."""
    monkeypatch.setattr(runs, "exec_payload", lambda: dict(EXEC))
    user = admin_user(engine_db)
    project = add_project(engine_db, user)
    access = editor_access(project, user)
    created = report_service.create_report(engine_db, access, "R", doc(PRINT_CELL))
    report = report_service.load_report(engine_db, created.id)
    assert report is not None

    def start() -> int:
        with new_session() as db_b:
            report_b = report_service.load_report(db_b, created.id)
            assert report_b is not None
            return runs.start_run(db_b, access, report_b, None).total

    with ThreadPoolExecutor(max_workers=1) as pool, new_session() as db_a:
        assert report_service.lock_report(db_a, created.id)
        future = pool.submit(start)
        done, _ = wait([future], timeout=0.3)
        assert not done
        report_a = report_service.load_report(db_a, created.id)
        assert report_a is not None
        report_service.save_report(
            db_a,
            access,
            report_a,
            expected=created.updated_at,
            name=None,
            markdown=doc(PRINT_CELL, EXPR_CELL),
        )
        assert future.result(timeout=15) == 2
