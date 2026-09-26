"""Report cell runs: `extract_cells`'s fence grammar, the sidecar carry-over
rule, the run lifecycle (start/supersede/stop/timeout) end to end through the
real `LocalExecutor` and IPython driver, boot healing, and authorization.
"""

import hashlib
import sys
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.api.routes.reports import router as reports_router
from pypsa_app.backend.models import Project, ProjectRole, Report, User
from pypsa_app.backend.services import report as report_service
from pypsa_app.backend.services import report_runs
from pypsa_app.backend.services.projects.workdir import (
    read_report_outputs,
    report_outputs_path,
    write_report_outputs,
)
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    anonymous,
    authenticate_as,
)
from tests.helpers.waiting import wait_for

PRINT_CELL = "print('hi')"
EXPR_CELL = "1 + 1"
EXPR_CELL_2 = "2 + 2"
FAIL_CELL = "1 / 0"
SLEEP_CELL = "import time\ntime.sleep(2)"
LONG_SLEEP_CELL = "import time\ntime.sleep(30)"


def _hash(code: str) -> str:
    return hashlib.sha256(code.rstrip("\n").encode()).hexdigest()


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


def test_extract_cells_hash_strips_one_trailing_newline() -> None:
    doc = f"```{{python}}\n{PRINT_CELL}\n\n```"
    cells = report_runs.extract_cells(doc)
    assert cells[0]["code"] == PRINT_CELL + "\n"
    assert cells[0]["hash"] == _hash(PRINT_CELL)


def test_extract_cells_multiple_cells_in_order() -> None:
    doc = _doc(PRINT_CELL, EXPR_CELL)
    cells = report_runs.extract_cells(doc)
    assert [c["index"] for c in cells] == [0, 1]
    assert cells[0]["code"] == PRINT_CELL
    assert cells[1]["code"] == EXPR_CELL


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
def client(app: FastAPI):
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
    report = create(client, project, markdown=_doc(PRINT_CELL, SLEEP_CELL))

    client.post(f"/reports/{report['id']}/run", json={})
    _wait_cell_done(client, report["id"], 0)

    stop = client.post(f"/reports/{report['id']}/run/stop")
    assert stop.status_code == 200, stop.text

    outputs = _wait_terminal(client, report["id"])
    assert outputs["run"]["state"] == "stopped"
    assert outputs["cells"][0]["outputs"]
    assert outputs["cells"][1]["outputs"] == []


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
