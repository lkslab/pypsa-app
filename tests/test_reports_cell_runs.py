"""Report cell runs: `extract_cells`'s fence grammar, the sidecar carry-over
rule, the run lifecycle (start/supersede/stop/timeout) end to end through the
real agent app (over ASGI) and IPython driver, boot healing, and authorization.
"""

import asyncio
import copy
import hashlib
import sys
import threading
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.api.routes.reports import router as reports_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import (
    project_dir,
    read_report_outputs,
    report_outputs_path,
    write_report_outputs,
)
from pypsa_app.backend.liveness import current_instance_id
from pypsa_app.backend.models import Project, ProjectRole, Report, User
from pypsa_app.backend.services import execution
from pypsa_app.backend.services.projects.project import delete_project_cascade
from pypsa_app.backend.services.reports import cell_runs as report_runs
from pypsa_app.backend.services.reports import report as report_service
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    anonymous,
    authenticate_as,
)
from tests.helpers.waiting import async_wait_for, wait_for

PRINT_CELL = "print('hi')"
EXPR_CELL = "1 + 1"
EXPR_CELL_2 = "2 + 2"
FAIL_CELL = "1 / 0"
LONG_SLEEP_CELL = "import time\ntime.sleep(30)"
# Long enough that an orphaned loser task (the bug the race tests below exist
# to catch) is still asleep well after the race and the stop that follows it
# settle, short enough to keep those tests fast.
RACE_SLEEP_CELL = "import time\ntime.sleep(2)"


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


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (reports_router, "/reports"),
        agent_exec_python=sys.executable,
    )


@pytest.fixture
def client(app: FastAPI, agent_asgi_sync: None):
    # Context-managed so the registry's background tasks share the same
    # event loop across requests, rather than a fresh one per call.
    with TestClient(app) as c:
        yield c


def caller(db: Session) -> User:
    return admin_user(db)


@pytest.fixture
def project(db: Session) -> Project:
    return add_project(db, caller(db))


def create(client: TestClient, project: Project, **body) -> dict:
    res = client.post(
        "/reports/",
        json={"name": "Overview", "project_id": str(project.id), **body},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _outputs(client: TestClient, report_id: str) -> dict:
    res = client.get(f"/reports/{report_id}/outputs")
    assert res.status_code == 200, res.text
    return res.json()


def _wait_terminal(client: TestClient, report_id: str, *, timeout: float = 15) -> dict:
    """Poll until the report's run reaches any non-"running" state."""

    def _check() -> dict | None:
        data = _outputs(client, report_id)
        run = data.get("run")
        if run is not None and run["state"] != "running":
            return data
        return None

    return wait_for(
        _check, timeout=timeout, message="run never reached a terminal state"
    )


def _wait_cell_done(
    client: TestClient, report_id: str, index: int, *, timeout: float = 15
):
    """Poll until `index`'s cell entry carries at least one output."""

    def _check() -> dict | None:
        data = _outputs(client, report_id)
        cells = data.get("cells") or []
        if len(cells) > index and cells[index]["outputs"]:
            return data
        return None

    return wait_for(_check, timeout=timeout, message="cell never reported outputs")


# ---------------------------------------------------------------------------
# Run lifecycle
# ---------------------------------------------------------------------------


def test_start_run_completes_and_matches_the_sidecar_on_disk(
    client: TestClient, db: Session, project: Project
) -> None:
    markdown = _doc(PRINT_CELL, EXPR_CELL)
    report = create(client, project, markdown=markdown)

    start = client.post(f"/reports/{report['id']}/run", json={})
    assert start.status_code == 202, start.text
    assert start.json()["state"] == "running"

    outputs = _wait_terminal(client, report["id"])
    assert outputs["run"]["state"] == "done"
    assert outputs["run"]["total"] == 2
    assert outputs["run"]["index"] == 2

    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    on_disk = read_report_outputs(row.project, row.id)
    assert on_disk == outputs

    expected = report_runs.extract_cells(markdown)
    assert [c["hash"] for c in outputs["cells"]] == [c["hash"] for c in expected]


def test_started_events_record_the_running_cell(
    client: TestClient, db: Session, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = create(client, project, markdown=_doc(PRINT_CELL, EXPR_CELL))
    hashes = [_hash(PRINT_CELL), _hash(EXPR_CELL)]

    async def _fake_stream(_request):
        for index, cell_hash in enumerate(hashes):
            yield {"event": "started", "index": index, "hash": cell_hash}
            yield {"event": "cell", "index": index, "hash": cell_hash, "ok": True}
        yield {"event": "end", "outcome": "done", "detail": None}

    runs: list[tuple[int | None, int]] = []
    original = report_runs.write_report_outputs

    def _recording_write(project_, report_id_, data):
        runs.append((data["run"].get("current"), data["run"]["index"]))
        return original(project_, report_id_, data)

    monkeypatch.setattr(execution, "stream_cell_run", _fake_stream)
    monkeypatch.setattr(report_runs, "write_report_outputs", _recording_write)

    start = client.post(f"/reports/{report['id']}/run", json={})
    assert start.json()["current"] is None
    outputs = _wait_terminal(client, report["id"])

    assert outputs["run"]["state"] == "done"
    # start_run's initial write, each started/cell pair, then the settle write.
    assert runs == [(None, 0), (0, 0), (0, 1), (1, 1), (1, 2), (1, 2)]


def test_out_of_range_started_index_is_ignored() -> None:
    sidecar = {"run": {"total": 1, "index": 0, "current": None}, "cells": []}

    changed = report_runs._apply_event(
        sidecar, {"event": "started", "index": 1, "hash": "h"}
    )

    assert changed is False
    assert sidecar["run"]["current"] is None


def test_a_sidecar_without_current_still_validates() -> None:
    outputs = report_runs.ReportOutputs.model_validate(
        {
            "run": {
                "state": "done",
                "started": "2026-09-01T00:00:00Z",
                "finished": "2026-09-01T00:00:05Z",
                "total": 1,
                "index": 1,
                "reason": None,
            },
            "cells": [],
        }
    )

    assert outputs.run is not None
    assert outputs.run.current is None


def test_upto_runs_a_prefix_and_keeps_the_rest_stale(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown=_doc(PRINT_CELL, EXPR_CELL))

    client.post(f"/reports/{report['id']}/run", json={})
    first = _wait_terminal(client, report["id"])
    assert first["run"]["state"] == "done"
    previous_cell2 = first["cells"][1]

    second = client.post(f"/reports/{report['id']}/run", json={"upto": 0})
    assert second.status_code == 202
    outputs = _wait_terminal(client, report["id"])

    assert outputs["run"]["total"] == 1
    assert outputs["cells"][1] == previous_cell2


def test_a_failing_middle_cell_keeps_later_cells_stale(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown=_doc(PRINT_CELL, EXPR_CELL, EXPR_CELL_2))

    client.post(f"/reports/{report['id']}/run", json={})
    baseline = _wait_terminal(client, report["id"])
    assert baseline["run"]["state"] == "done"
    baseline_cell3 = baseline["cells"][2]
    assert baseline_cell3["outputs"]

    edited = _doc(PRINT_CELL, FAIL_CELL, EXPR_CELL_2)
    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "markdown": edited},
    )
    assert res.status_code == 200, res.text

    client.post(f"/reports/{report['id']}/run", json={})
    outputs = _wait_terminal(client, report["id"])

    assert outputs["run"]["state"] == "error"
    assert outputs["cells"][2] == baseline_cell3


def test_start_during_a_slow_run_supersedes_it(
    client: TestClient, db: Session, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = create(client, project, markdown=_doc(LONG_SLEEP_CELL))

    states: list[str] = []
    original = report_runs.write_report_outputs

    def _spy(project_, report_id_, data):
        states.append(data["run"]["state"])
        return original(project_, report_id_, data)

    monkeypatch.setattr(report_runs, "write_report_outputs", _spy)

    first = client.post(f"/reports/{report['id']}/run", json={})
    assert first.status_code == 202

    # Swap in a fast cell before superseding, so the second run settles
    # quickly instead of running its own 30 s sleep: the first run's already
    # -dispatched subprocess is unaffected, it snapshotted the sleep code at
    # its own start_run time.
    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "markdown": _doc(PRINT_CELL)},
    )
    assert res.status_code == 200, res.text

    second = client.post(f"/reports/{report['id']}/run", json={})
    assert second.status_code == 202

    outputs = _wait_terminal(client, report["id"])
    assert outputs["run"]["state"] == "done"
    assert "superseded" in states


def test_stop_during_a_slow_run(
    client: TestClient, db: Session, project: Project
) -> None:
    # A generous sleep: a short one risks losing the race on a loaded CI box,
    # the stop landing after the cell finished on its own, which would make
    # the `cells[1]["outputs"] == []` assertion below vacuous.
    report = create(client, project, markdown=_doc(PRINT_CELL, LONG_SLEEP_CELL))

    client.post(f"/reports/{report['id']}/run", json={})
    _wait_cell_done(client, report["id"], 0)

    stop = client.post(f"/reports/{report['id']}/run/stop")
    assert stop.status_code == 200, stop.text

    outputs = _wait_terminal(client, report["id"])
    assert outputs["run"]["state"] == "stopped"
    assert outputs["cells"][0]["outputs"]
    assert outputs["cells"][1]["outputs"] == []


def test_stop_while_a_cell_write_is_in_flight_settles_terminal(
    client: TestClient, db: Session, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancellation racing `_consume`'s per-cell write must not let that
    write's stale "running" snapshot land on disk after the settle write --
    `finally` has to wait for it first. Simulated by freezing the snapshot a
    slow `write_report_outputs` receives before it sleeps, so the delayed
    write, once released, always carries the stale state it started with,
    regardless of when it actually reaches disk relative to the settle write.
    """
    report = create(client, project, markdown=_doc(PRINT_CELL, LONG_SLEEP_CELL))

    write_started = threading.Event()
    write_landed = threading.Event()
    release_write = threading.Event()
    original = report_runs.write_report_outputs

    def _slow_write(project_, report_id_, data):
        # Only the write following cell 0's own completion (`index` bumped
        # off its initial 0) is the one to slow down -- `start_run`'s own
        # initial write is synchronous, on the request's own thread, and
        # blocking that one here would hang the `run` call itself.
        if data["run"]["state"] == "running" and data["run"]["index"] > 0:
            stale = copy.deepcopy(data)
            write_started.set()
            release_write.wait(timeout=10)
            try:
                return original(project_, report_id_, stale)
            finally:
                write_landed.set()
        return original(project_, report_id_, data)

    monkeypatch.setattr(report_runs, "write_report_outputs", _slow_write)

    client.post(f"/reports/{report['id']}/run", json={})
    assert write_started.wait(timeout=10), "the per-cell write never started"

    # Let the in-flight write stay blocked past the `stop` call itself, so a
    # regression that stops waiting for it would return `stop` before the
    # stale write lands.
    threading.Timer(0.3, release_write.set).start()

    stop = client.post(f"/reports/{report['id']}/run/stop")
    assert stop.status_code == 200, stop.text

    # What matters is what's on disk once the delayed write has had time to
    # land, not just what `stop` itself returned.
    wait_for(
        lambda: True if write_landed.is_set() else None,
        timeout=10,
        message="the delayed write never landed",
    )

    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    on_disk = read_report_outputs(row.project, row.id)
    assert on_disk is not None
    assert on_disk["run"]["state"] == "stopped"


def test_stop_with_no_active_run_is_a_noop(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown=_doc(PRINT_CELL))

    res = client.post(f"/reports/{report['id']}/run/stop")

    assert res.status_code == 200, res.text
    assert res.json() == {"run": None, "cells": []}


def test_report_run_timeout_override_ends_timeout(
    client: TestClient, db: Session, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module.settings, "report_run_timeout", 1)
    report = create(client, project, markdown=_doc(LONG_SLEEP_CELL))

    client.post(f"/reports/{report['id']}/run", json={})
    outputs = _wait_terminal(client, report["id"], timeout=20)

    assert outputs["run"]["state"] == "timeout"


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def test_start_run_with_no_cells_is_422(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown="just prose, no fenced cell")

    res = client.post(f"/reports/{report['id']}/run", json={})

    assert res.status_code == 422, res.text


def test_start_run_with_out_of_range_upto_is_422(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown=_doc(PRINT_CELL, EXPR_CELL))

    res = client.post(f"/reports/{report['id']}/run", json={"upto": 2})

    assert res.status_code == 422, res.text


def test_start_run_is_503_when_exec_is_disabled(
    client: TestClient, db: Session, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(report_runs, "exec_payload", lambda: None)
    report = create(client, project, markdown=_doc(PRINT_CELL))

    res = client.post(f"/reports/{report['id']}/run", json={})

    assert res.status_code == 503, res.text


# ---------------------------------------------------------------------------
# Concurrency
# ---------------------------------------------------------------------------


async def _wait_cell0_reported(
    project: Project, report_id: uuid.UUID, *, wait_seconds: float = 10
) -> None:
    """Async-poll (never `time.sleep`: this test drives the background task
    on the very same event loop) until cell 0's outputs land, i.e. the
    process is genuinely past its first cell and into the sleep."""

    def _reported() -> bool | None:
        data = read_report_outputs(project, report_id)
        cells = (data or {}).get("cells") or []
        return True if cells and cells[0]["outputs"] else None

    await async_wait_for(
        _reported,
        timeout=wait_seconds,
        interval=0.05,
        message="cell 0 never reported outputs",
    )


@pytest.mark.usefixtures("agent_asgi")
async def test_concurrent_starts_leave_exactly_one_stoppable_run(
    db: Session, project: Project
) -> None:
    """Two starts racing while a run is already live (a double-click, two
    editors) must not both schedule a replacement: the loser would run on,
    orphaned, unreachable by `/run/stop`, and would keep writing to the
    sidecar after the "winner" is stopped.

    A genuine race needs `registry.cancel` to actually suspend (awaiting a
    live task's own cancellation) rather than short-circuit on "nothing
    running" -- without something already live, two `start_run` calls
    launched together would run back to back within one event-loop tick, with
    no real window to lose a race in. So a first run is started and left
    running the *slow* half of `RACE_SLEEP_CELL`, then raced against two more
    starts of the same report.

    `registry.schedule` is spied on to remember every task it ever creates
    for this report, not just the one currently tracked: a lost race
    (removing `start_run`'s lock reproduces it) leaves exactly one of those
    tasks superseded without ever being cancelled, so it is still running --
    and thus not `.done()` -- long after the "winner" has been stopped and
    `is_active` has gone quiet, which is the orphan this test exists to catch.

    `project` (like `db`) resolves through this module's own `app` fixture,
    which sets `agent_exec_python=sys.executable` -- no client/HTTP layer
    involved, `start_run` is driven directly so the race is exactly the one
    inside `cell_runs.py`, not whatever ordering a TestClient happens to
    give two threads.
    """
    report = report_service.create_report(
        db, project, "R", _doc(PRINT_CELL, RACE_SLEEP_CELL)
    )
    registry = report_runs.ReportRunRegistry()

    created: list[asyncio.Task[None]] = []
    original_schedule = registry.schedule

    def _spy_schedule(report_id_: uuid.UUID, coro: object) -> None:
        original_schedule(report_id_, coro)
        created.append(registry._tasks[report_id_])

    registry.schedule = _spy_schedule  # type: ignore[method-assign]

    async def _start() -> report_runs.ReportRun:
        return await report_runs.start_run(
            db, report, project, registry, None, user_id="tester"
        )

    await _start()
    await _wait_cell0_reported(project, report.id)
    assert registry.is_active(report.id)

    await asyncio.gather(_start(), _start())
    # Let the surviving task's own first tick actually run before cancelling
    # it below, rather than cancelling a task that has not been scheduled
    # onto the loop even once yet.
    await asyncio.sleep(0)

    # Exactly one task survives the race and is the one `is_active`/`stop_run`
    # can actually reach.
    assert registry.is_active(report.id)
    outputs = await report_runs.stop_run(report, project, registry)
    assert outputs.run is not None
    assert outputs.run.state == "stopped"
    assert not registry.is_active(report.id)

    # Every task this test ever caused to be scheduled -- the initial one and
    # both racers' replacements -- has actually reached a terminal state. An
    # orphaned loser would still be pending here: invisible to `is_active`,
    # unreachable by `stop_run`, yet still running its sleep and still able to
    # write to the sidecar.
    assert all(t.done() for t in created)

    settled = read_report_outputs(project, report.id)
    assert settled is not None
    assert settled["run"]["state"] == "stopped"


# ---------------------------------------------------------------------------
# Boot healing
# ---------------------------------------------------------------------------


def test_mark_orphaned_report_runs_settles_a_running_sidecar(
    db: Session, project: Project
) -> None:
    report = report_service.create_report(db, project, "R", _doc(PRINT_CELL))
    write_report_outputs(
        project,
        report.id,
        {
            "run": {
                "state": "running",
                "started": "2024-01-01T00:00:00",
                "finished": None,
                "total": 1,
                "index": 0,
                "reason": None,
            },
            "cells": [],
        },
    )

    healed = report_runs.mark_orphaned_report_runs()

    assert healed >= 1
    data = read_report_outputs(project, report.id)
    assert data is not None
    assert data["run"]["state"] == "error"
    assert data["run"]["reason"] == "The app restarted while the run was active"


# ---------------------------------------------------------------------------
# Clear outputs / delete
# ---------------------------------------------------------------------------


def test_clear_outputs_deletes_the_sidecar(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown=_doc(PRINT_CELL))
    client.post(f"/reports/{report['id']}/run", json={})
    _wait_terminal(client, report["id"])

    res = client.delete(f"/reports/{report['id']}/outputs")
    assert res.status_code == 200, res.text

    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    assert not report_outputs_path(row.project, row.id).exists()
    assert _outputs(client, report["id"]) == {"run": None, "cells": []}


def test_deleting_the_report_removes_the_sidecar(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown=_doc(PRINT_CELL))
    client.post(f"/reports/{report['id']}/run", json={})
    _wait_terminal(client, report["id"])
    path = report_outputs_path(project, uuid.UUID(report["id"]))
    assert path.exists()

    res = client.delete(f"/reports/{report['id']}")
    assert res.status_code == 200, res.text
    assert not path.exists()


def test_clearing_outputs_while_a_run_is_live_cancels_it(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown=_doc(LONG_SLEEP_CELL))
    start = client.post(f"/reports/{report['id']}/run", json={})
    assert start.status_code == 202, start.text

    res = client.delete(f"/reports/{report['id']}/outputs")

    assert res.status_code == 200, res.text
    assert not report_outputs_path(project, uuid.UUID(report["id"])).exists()
    assert _outputs(client, report["id"]) == {"run": None, "cells": []}


def test_deleting_the_report_while_a_run_is_live_cancels_it(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown=_doc(LONG_SLEEP_CELL))
    start = client.post(f"/reports/{report['id']}/run", json={})
    assert start.status_code == 202, start.text
    path = report_outputs_path(project, uuid.UUID(report["id"]))

    res = client.delete(f"/reports/{report['id']}")

    assert res.status_code == 200, res.text
    assert not path.exists()
    assert client.get(f"/reports/{report['id']}").status_code == 404


# ---------------------------------------------------------------------------
# Run owner
# ---------------------------------------------------------------------------


def _owner(db: Session, report_id: str) -> uuid.UUID | None:
    db.expire_all()
    row = db.get(Report, uuid.UUID(report_id))
    assert row is not None
    return row.run_owner_instance_id


def _wait_owner_cleared(db: Session, report_id: str) -> None:
    wait_for(
        lambda: True if _owner(db, report_id) is None else None,
        timeout=15,
        message="run owner never cleared",
    )


def test_run_owner_is_set_while_running_and_cleared_when_done(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown=_doc(LONG_SLEEP_CELL))
    assert _owner(db, report["id"]) is None

    assert client.post(f"/reports/{report['id']}/run", json={}).status_code == 202
    assert _owner(db, report["id"]) == current_instance_id()
    # The owner stamp is not an edit: the editor's save token stays valid.
    assert (
        client.get(f"/reports/{report['id']}").json()["updated_at"]
        == (report["updated_at"])
    )

    client.post(f"/reports/{report['id']}/run/stop")
    _wait_terminal(client, report["id"])
    _wait_owner_cleared(db, report["id"])


def test_run_owner_is_cleared_after_a_run_finishes_on_its_own(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown=_doc(PRINT_CELL))
    client.post(f"/reports/{report['id']}/run", json={})

    outputs = _wait_terminal(client, report["id"])

    assert outputs["run"]["state"] == "done"
    _wait_owner_cleared(db, report["id"])


def test_superseding_run_ends_up_owning_the_report(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown=_doc(LONG_SLEEP_CELL))
    client.post(f"/reports/{report['id']}/run", json={})

    # The superseded task's release must land before the new stamp, never after.
    second = client.post(f"/reports/{report['id']}/run", json={})

    assert second.status_code == 202
    assert _owner(db, report["id"]) == current_instance_id()

    client.post(f"/reports/{report['id']}/run/stop")
    _wait_owner_cleared(db, report["id"])


# ---------------------------------------------------------------------------
# Project delete cascade
# ---------------------------------------------------------------------------


async def test_deleting_a_project_cancels_a_live_run_and_recreates_no_dir(
    db: Session, project: Project
) -> None:
    """Without cancelling the run first, its task keeps writing into the
    just-removed workdir, recreating `.pypsa-app/` after the delete."""
    report = report_service.create_report(db, project, "R", _doc(LONG_SLEEP_CELL))
    registry = report_runs.ReportRunRegistry()
    await report_runs.start_run(db, report, project, registry, None, user_id="tester")
    assert registry.is_active(report.id)
    workdir = project_dir(project)
    task = registry._tasks[report.id]

    await delete_project_cascade(project, db, BackendRegistry(), registry)

    assert not registry.is_active(report.id)
    assert not workdir.exists()

    # A would-be orphaned task could still (wrongly) recreate the dir; the
    # cascade already awaited its cancellation, so it must be finished.
    await async_wait_for(
        lambda: True if task.done() else None,
        timeout=5,
        message="the cancelled run task never finished",
    )
    assert not workdir.exists()


async def test_start_queued_on_a_project_delete_refuses_once_the_report_is_gone(
    db: Session, project: Project
) -> None:
    """A `start_run` queued on the report's lock while a project delete holds
    it must not schedule a run for a report the delete has since removed --
    recreating the sidecar (and this provisioned project's `.pypsa-app/`
    dir) behind the delete's back.

    `delete_project_cascade` acquires every affected report's lock before it
    does anything else and holds it for its whole synchronous remainder (see
    its docstring), so the queued start below is guaranteed to still be
    waiting on the lock when the delete finally releases it -- at which
    point the report row is already gone and committed, and `start_run`'s own
    existence recheck under that same lock is what makes it refuse instead of
    reviving the report.

    The queued start runs on its own session (`new_session()`), holding a
    `Report` this session already loaded into its identity map before the
    delete ever runs -- the same shape a second concurrent request's session
    would have. A plain `db.get` would hand back that identity-mapped
    instance with no SELECT at all, oblivious to the other session's
    committed delete; only `populate_existing=True` forces a real one.
    """
    report = report_service.create_report(db, project, "R", _doc(LONG_SLEEP_CELL))
    registry = report_runs.ReportRunRegistry()
    await report_runs.start_run(db, report, project, registry, None, user_id="tester")
    assert registry.is_active(report.id)
    workdir = project_dir(project)
    task = registry._tasks[report.id]

    queued: list[BaseException] = []

    with new_session() as queued_db:
        queued_report = queued_db.get(Report, report.id)
        assert queued_report is not None
        loaded_report: Report = queued_report

        async def _queued_start() -> None:
            try:
                await report_runs.start_run(
                    queued_db, loaded_report, project, registry, None, user_id="tester"
                )
            except report_runs.ReportGoneError as exc:
                queued.append(exc)

        # Listed first, so its task is scheduled -- and gets to acquire the
        # report's lock -- before `_queued_start`'s task ever gets a turn; see the
        # docstring above.
        await asyncio.gather(
            delete_project_cascade(project, db, BackendRegistry(), registry),
            _queued_start(),
        )

    assert len(queued) == 1

    assert not registry.is_active(report.id)
    assert not workdir.exists()

    # No orphan is left running that could recreate the just-removed dir.
    await async_wait_for(
        lambda: True if task.done() else None,
        timeout=5,
        message="the cancelled run task never finished",
    )
    assert not workdir.exists()


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------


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

    assert client.get(f"/reports/{report['id']}/outputs").status_code == 200
    assert client.post(f"/reports/{report['id']}/run", json={}).status_code == 403
    assert client.post(f"/reports/{report['id']}/run/stop").status_code == 403
    assert client.delete(f"/reports/{report['id']}/outputs").status_code == 403


def test_anonymous_is_401_and_unknown_report_is_404(
    app: FastAPI, client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown=_doc(PRINT_CELL))

    anonymous(app)
    assert client.get(f"/reports/{report['id']}/outputs").status_code == 401

    authenticate_as(app, admin_user(db))
    assert client.get(f"/reports/{uuid.uuid4()}/outputs").status_code == 404


def test_a_non_member_gets_404_on_every_run_endpoint(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    report = create(client, project, markdown=_doc(PRINT_CELL))

    # No membership row at all on the project, unlike the viewer case above.
    authenticate_as(app, add_user(db))

    assert client.get(f"/reports/{report['id']}/outputs").status_code == 404
    assert client.post(f"/reports/{report['id']}/run", json={}).status_code == 404
    assert client.post(f"/reports/{report['id']}/run/stop").status_code == 404
    assert client.delete(f"/reports/{report['id']}/outputs").status_code == 404
