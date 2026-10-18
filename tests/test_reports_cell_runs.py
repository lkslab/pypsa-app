"""Report cell runs: `extract_cells`'s fence grammar, the sidecar carry-over
rule, and the run lifecycle over the api's HTTP surface: the real agent app
(over ASGI, pushing into the api) for the end-to-end cases, `FakeCellAgent` for
the control-flow ones (stop, clear, supersede, reap, restart, replicas), and
authorization.
"""

import asyncio
import hashlib
import sys
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from agent_contract.schemas import CellRunJob, PushBatch, PushEvent
from pypsa_app.backend.agent.main import create_app as create_agent_app
from pypsa_app.backend.agent.push import HttpPushSink
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes.reports import router as reports_router
from pypsa_app.backend.claims import db_now
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import (
    project_dir,
    read_report_outputs,
    report_outputs_path,
    write_report_file,
)
from pypsa_app.backend.models import (
    Project,
    ProjectRole,
    ReportCellRun,
    ReportRunStatus,
)
from pypsa_app.backend.services.agent import endpoint
from pypsa_app.backend.services.execution import ExecutionHostError
from pypsa_app.backend.services.projects.project import delete_project_cascade
from pypsa_app.backend.services.reports import cell_runs as report_runs
from pypsa_app.backend.services.reports import report as report_service
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.tasks import reaper
from runner.percall.runtime import ProcessRuntime
from tests.helpers.agent_asgi import StreamingASGITransport
from tests.helpers.fake_agent import (
    FakeCellAgent,
    Pause,
    cell_done,
    end,
    started,
)
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    anonymous,
    authenticate_as,
    cookie_or_bearer_as,
)
from tests.helpers.waiting import async_wait_for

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


@pytest.fixture
def app(app_factory) -> FastAPI:
    app = app_factory(
        (reports_router, REPORTS),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        agent_app_url="http://api",
        agent_exec_python=sys.executable,
        exec_runtime="unsafe-process",
    )
    with new_session() as s:
        cookie_or_bearer_as(app, admin_user(s))
    return app


def _second_replica() -> FastAPI:
    """Another api process on the same database and data dir."""
    other = FastAPI()
    install_exception_handlers(other)
    other.state.backend_registry = BackendRegistry()
    other.include_router(reports_router, prefix=REPORTS)
    with new_session() as s:
        cookie_or_bearer_as(other, admin_user(s))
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
async def fake(app: FastAPI) -> AsyncIterator[FakeCellAgent]:
    agent = FakeCellAgent(app)
    agent.configure()
    yield agent
    await agent.aclose()
    endpoint.reset()


@pytest.fixture
async def real_agent(app: FastAPI) -> AsyncIterator[None]:
    def sink_factory(url: str, token: str) -> HttpPushSink:
        return HttpPushSink(url, token, transport=StreamingASGITransport(app))

    agent_app = create_agent_app(runtime=ProcessRuntime(), sink_factory=sink_factory)
    async with agent_app.router.lifespan_context(agent_app):
        endpoint.configure("http://agent", lambda: StreamingASGITransport(agent_app))
        try:
            yield
        finally:
            endpoint.reset()


@pytest.fixture
def project(db: Session) -> Project:
    return add_project(db, admin_user(db))


def _new_report(db: Session, project: Project, markdown: str) -> uuid.UUID:
    return report_service.create_report(db, project, "R", markdown).id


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


async def _wait(predicate, message: str, timeout: float = 10):  # noqa: ASYNC109 poll deadline
    return await async_wait_for(
        lambda: predicate() or None, timeout=timeout, interval=0.02, message=message
    )


async def _push_as(
    app: FastAPI, job: CellRunJob, *events: tuple[int, str, dict]
) -> httpx.Response:
    batch = PushBatch(
        events=[PushEvent(seq=seq, event=name, data=data) for seq, name, data in events]
    )
    async with httpx.AsyncClient(
        transport=StreamingASGITransport(app),
        base_url="http://t",
        headers={"Authorization": f"Bearer {job.token}"},
    ) as client:
        return await client.post(
            job.push_url,
            json=batch.model_dump(mode="json"),
            headers={"Accept": "application/json"},
        )


def _pause_script(*after) -> tuple[asyncio.Event, list]:
    gate = asyncio.Event()
    return gate, [started(0), Pause(gate), *after]


# ---------------------------------------------------------------------------
# Real agent: runs end to end
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("real_agent")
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


@pytest.mark.usefixtures("real_agent")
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


@pytest.mark.usefixtures("real_agent")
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


@pytest.mark.usefixtures("real_agent")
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
    api: httpx.AsyncClient, fake: FakeCellAgent, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, "just prose\n")

    assert (await _start(api, report_id)).status_code == 422
    assert _rows(report_id) == []


async def test_start_run_with_out_of_range_upto_is_422(
    api: httpx.AsyncClient, fake: FakeCellAgent, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(PRINT_CELL, EXPR_CELL))

    assert (await _start(api, report_id, upto=2)).status_code == 422
    assert _rows(report_id) == []


async def test_start_run_is_503_when_exec_is_disabled(
    api: httpx.AsyncClient,
    fake: FakeCellAgent,
    db: Session,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(report_runs, "exec_payload", lambda: None)
    report_id = _new_report(db, project, _doc(PRINT_CELL))

    assert (await _start(api, report_id)).status_code == 503
    assert fake.jobs == []


async def test_an_unreachable_agent_leaves_the_run_in_error_with_the_detail(
    api: httpx.AsyncClient, fake: FakeCellAgent, db: Session, project: Project
) -> None:
    fake.start_status = 503
    fake.start_detail = "Agent service is shutting down"
    report_id = _new_report(db, project, _doc(PRINT_CELL))

    start = await _start(api, report_id)

    assert start.status_code == 202, start.text
    assert start.json()["state"] == "error"
    outputs = await _outputs(api, report_id)
    assert outputs["run"]["state"] == "error"
    assert outputs["run"]["reason"] == "Agent service is shutting down"
    assert _statuses(report_id) == [ReportRunStatus.ERROR]


async def test_a_cancelled_start_still_settles_a_failed_handover_to_error(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    db: Session,
    project: Project,
) -> None:
    report_id = _new_report(db, project, _doc(PRINT_CELL))
    entered = asyncio.Event()
    release = asyncio.Event()

    async def failing_handover(job: CellRunJob) -> None:
        entered.set()
        await release.wait()
        raise ExecutionHostError(503, "Agent service is shutting down")

    monkeypatch.setattr(report_runs.execution, "start_cell_run", failing_handover)
    caller = asyncio.create_task(
        report_runs.start_run(report_id, project, None, user_id=uuid.uuid4())
    )
    await asyncio.wait_for(entered.wait(), 10)
    assert _statuses(report_id) == [ReportRunStatus.RUNNING]

    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    release.set()

    await _wait(
        lambda: _statuses(report_id) == [ReportRunStatus.ERROR], "the row to settle"
    )
    assert _rows(report_id)[0].reason == "Agent service is shutting down"


# ---------------------------------------------------------------------------
# Lifecycle, with the fake agent
# ---------------------------------------------------------------------------


async def test_start_seeds_the_sidecar_to_the_documents_full_length(
    api: httpx.AsyncClient, fake: FakeCellAgent, db: Session, project: Project
) -> None:
    gate, fake.script = _pause_script()
    report_id = _new_report(db, project, _doc(PRINT_CELL, EXPR_CELL, EXPR_CELL_2))

    start = await _start(api, report_id, upto=0)

    assert start.status_code == 202, start.text
    data = read_report_outputs(project, report_id)
    assert data is not None
    assert len(data["cells"]) == 3
    gate.set()


async def test_started_events_record_the_running_cell(
    api: httpx.AsyncClient, fake: FakeCellAgent, db: Session, project: Project
) -> None:
    gate, fake.script = _pause_script(cell_done(0, _hash(PRINT_CELL), "hi"), end())
    report_id = _new_report(db, project, _doc(PRINT_CELL, EXPR_CELL))

    await _start(api, report_id)
    await _wait(lambda: _rows(report_id)[0].current == 0, "started never recorded")
    outputs = await _outputs(api, report_id)
    assert outputs["run"]["current"] == 0
    assert outputs["run"]["index"] == 0

    gate.set()
    final = await _wait_terminal(api, report_id)
    assert final["run"]["state"] == "done"
    assert final["run"]["index"] == 1
    assert final["cells"][0]["outputs"] == [{"type": "stream", "text": "hi"}]


async def test_a_second_start_supersedes_the_first(
    app: FastAPI,
    api: httpx.AsyncClient,
    fake: FakeCellAgent,
    db: Session,
    project: Project,
) -> None:
    gate, fake.script = _pause_script()
    report_id = _new_report(db, project, _doc(PRINT_CELL))

    assert (await _start(api, report_id)).status_code == 202
    assert (await _start(api, report_id)).status_code == 202

    assert sorted(s.value for s in _statuses(report_id)) == ["running", "superseded"]
    first = fake.jobs[0]
    # The first job's next push is acked with cancel and lands nothing.
    res = await _push_as(
        app,
        first,
        (
            2,
            "cell",
            {"index": 0, "hash": _hash(PRINT_CELL), "outputs": ["late"]},
        ),
    )
    assert res.status_code == 200, res.text
    assert res.json()["cancel"] is True
    data = read_report_outputs(project, report_id)
    assert data is not None
    assert data["cells"][0]["outputs"] == []
    gate.set()


async def test_two_concurrent_starts_leave_exactly_one_running_row(
    api: httpx.AsyncClient, fake: FakeCellAgent, db: Session, project: Project
) -> None:
    gate, fake.script = _pause_script()
    report_id = _new_report(db, project, _doc(PRINT_CELL))

    responses = await asyncio.gather(
        _start(api, report_id), _start(api, report_id), _start(api, report_id)
    )

    assert {r.status_code for r in responses} <= {202, 409}
    assert 202 in {r.status_code for r in responses}
    assert _statuses(report_id).count(ReportRunStatus.RUNNING) == 1
    assert len(_rows(report_id)) <= 2
    gate.set()


async def test_stop_mid_run_shows_stopped_and_the_agent_stops(
    api: httpx.AsyncClient, fake: FakeCellAgent, db: Session, project: Project
) -> None:
    gate, fake.script = _pause_script(end())
    report_id = _new_report(db, project, _doc(PRINT_CELL))
    await _start(api, report_id)
    await _wait(lambda: fake.pushes, "the agent never pushed")

    stop = await api.post(f"{REPORTS}/{report_id}/run/stop")

    assert stop.status_code == 200, stop.text
    assert stop.json()["run"]["state"] == "stopped"
    await _wait(lambda: fake.cancelled, "the agent never saw the cancel")
    await fake.settled()
    assert fake.pushes[-1].final == "cancelled"
    assert _statuses(report_id) == [ReportRunStatus.STOPPED]
    gate.set()


async def test_stop_with_nothing_running_is_a_noop(
    api: httpx.AsyncClient, fake: FakeCellAgent, db: Session, project: Project
) -> None:
    report_id = _new_report(db, project, _doc(PRINT_CELL))

    res = await api.post(f"{REPORTS}/{report_id}/run/stop")

    assert res.status_code == 200, res.text
    assert res.json() == {"run": None, "cells": []}


async def test_clear_mid_run_empties_the_outputs_and_the_next_push_is_410(
    api: httpx.AsyncClient, fake: FakeCellAgent, db: Session, project: Project
) -> None:
    gate, fake.script = _pause_script(end())
    report_id = _new_report(db, project, _doc(PRINT_CELL))
    await _start(api, report_id)
    await _wait(lambda: fake.pushes, "the agent never pushed")

    res = await api.delete(f"{REPORTS}/{report_id}/outputs")

    assert res.status_code == 200, res.text
    assert await _outputs(api, report_id) == {"run": None, "cells": []}
    await _wait(lambda: fake.gone, "the agent was never refused")
    assert _rows(report_id) == []
    assert not report_outputs_path(project, report_id).exists()
    gate.set()


async def test_deleting_the_report_mid_run_is_410_and_recreates_no_sidecar(
    api: httpx.AsyncClient, fake: FakeCellAgent, db: Session, project: Project
) -> None:
    gate, fake.script = _pause_script(end())
    report_id = _new_report(db, project, _doc(PRINT_CELL))
    await _start(api, report_id)
    await _wait(lambda: fake.pushes, "the agent never pushed")

    res = await api.delete(f"{REPORTS}/{report_id}")

    assert res.status_code == 200, res.text
    await _wait(lambda: fake.gone, "the agent was never refused")
    assert _rows(report_id) == []
    assert not report_outputs_path(project, report_id).exists()
    gate.set()


async def test_deleting_the_project_mid_run_recreates_no_workdir(
    api: httpx.AsyncClient, fake: FakeCellAgent, db: Session, project: Project
) -> None:
    gate, fake.script = _pause_script(end())
    report_id = _new_report(db, project, _doc(PRINT_CELL))
    workdir = project_dir(project)
    await _start(api, report_id)
    await _wait(lambda: fake.pushes, "the agent never pushed")

    await delete_project_cascade(project, db, BackendRegistry())

    await _wait(lambda: fake.gone, "the agent was never refused")
    assert not workdir.exists()
    gate.set()


# ---------------------------------------------------------------------------
# Reaping
# ---------------------------------------------------------------------------


def _age(
    report_id: uuid.UUID, *, heartbeat: int | None = None, created: int | None = None
) -> None:
    values: dict = {}
    if heartbeat is not None:
        values["heartbeat_at"] = db_now(-timedelta(seconds=heartbeat))
    if created is not None:
        values["created_at"] = db_now(-timedelta(seconds=created))
    with new_session() as s:
        s.execute(
            update(ReportCellRun)
            .where(ReportCellRun.report_id == report_id)
            .values(**values)
        )
        s.commit()


async def test_a_killed_agent_is_reaped_to_error_once_its_heartbeat_is_stale(
    api: httpx.AsyncClient, fake: FakeCellAgent, db: Session, project: Project
) -> None:
    _gate, fake.script = _pause_script()
    report_id = _new_report(db, project, _doc(PRINT_CELL))
    await _start(api, report_id)
    await _wait(lambda: fake.pushes, "the agent never pushed")
    fake.halt()
    await fake.settled()

    # A fresh heartbeat is left alone.
    assert reaper.reap().report_runs == 0
    assert _statuses(report_id) == [ReportRunStatus.RUNNING]

    _age(report_id, heartbeat=40)
    assert reaper.reap().report_runs == 1

    outputs = await _outputs(api, report_id)
    assert outputs["run"]["state"] == "error"
    assert outputs["run"]["reason"] == "The execution host stopped reporting this run"


async def test_a_run_past_the_backstop_times_out_despite_a_fresh_heartbeat(
    api: httpx.AsyncClient, fake: FakeCellAgent, db: Session, project: Project
) -> None:
    gate, fake.script = _pause_script()
    report_id = _new_report(db, project, _doc(PRINT_CELL))
    await _start(api, report_id)
    await _wait(lambda: fake.pushes, "the agent never pushed")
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
    gate.set()


# ---------------------------------------------------------------------------
# Restart and replicas
# ---------------------------------------------------------------------------


async def test_a_run_survives_the_api_restarting_under_it(
    app: FastAPI,
    api: httpx.AsyncClient,
    fake: FakeCellAgent,
    db: Session,
    project: Project,
) -> None:
    gate, fake.script = _pause_script(cell_done(0, _hash(PRINT_CELL), "hi"), end())
    report_id = _new_report(db, project, _doc(PRINT_CELL))
    await _start(api, report_id)
    await _wait(lambda: fake.pushes, "the agent never pushed")

    # App A is gone, the agent's pushes now reach app B on the same database.
    restarted = _second_replica()
    fake.api = restarted
    gate.set()
    await fake.settled()

    async with _viewer(restarted) as on_b:
        outputs = await _wait_terminal(on_b, report_id)
    assert outputs["run"]["state"] == "done"
    assert outputs["cells"][0]["outputs"] == [{"type": "stream", "text": "hi"}]


async def test_a_run_started_on_one_replica_is_stopped_from_the_other(
    api: httpx.AsyncClient, fake: FakeCellAgent, db: Session, project: Project
) -> None:
    gate, fake.script = _pause_script(end())
    report_id = _new_report(db, project, _doc(PRINT_CELL))
    await _start(api, report_id)
    await _wait(lambda: fake.pushes, "the agent never pushed")

    async with _viewer(_second_replica()) as on_b:
        stop = await on_b.post(f"{REPORTS}/{report_id}/run/stop")
        assert stop.json()["run"]["state"] == "stopped"

    await _wait(lambda: fake.cancelled, "the agent never saw the cancel")
    assert _statuses(report_id) == [ReportRunStatus.STOPPED]
    gate.set()


async def test_a_run_started_on_one_replica_is_superseded_from_the_other(
    api: httpx.AsyncClient, fake: FakeCellAgent, db: Session, project: Project
) -> None:
    gate, fake.script = _pause_script(end())
    report_id = _new_report(db, project, _doc(PRINT_CELL))
    await _start(api, report_id)

    async with _viewer(_second_replica()) as on_b:
        assert (await _start(on_b, report_id)).status_code == 202

    assert _statuses(report_id).count(ReportRunStatus.RUNNING) == 1
    assert ReportRunStatus.SUPERSEDED in _statuses(report_id)
    gate.set()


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
