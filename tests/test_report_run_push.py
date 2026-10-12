"""Report run push: the scoped route, the row fold, the sidecar and the settle."""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.api.routes.reports import router as reports_router
from pypsa_app.backend.auth.credentials import mint_scoped_credential
from pypsa_app.backend.claims import db_now
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import (
    read_report_outputs,
    report_outputs_path,
    write_report_outputs,
)
from pypsa_app.backend.models import (
    Project,
    Report,
    ReportCellRun,
    ReportRunStatus,
    utcnow,
)
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.users import add_project, add_user, bearer_identity

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

PUSH = f"{API_V1_PREFIX}/reports/{{}}/runs/{{}}/push"
TOTAL = 3


def _ev(seq: int, event: str, **data: Any) -> dict[str, Any]:
    return {"seq": seq, "event": event, "data": data}


def _cell(seq: int, index: int, hash_: str = "h", out: str = "x") -> dict[str, Any]:
    return _ev(
        seq, "cell", index=index, hash=hash_, outputs=[{"type": "stream", "text": out}]
    )


class _Run:
    def __init__(self, db: Session, *, sidecar: bool = True) -> None:
        self.user = add_user(db)
        self.project: Project = add_project(db, self.user)
        report = Report(project_id=self.project.id, name="r")
        db.add(report)
        db.commit()
        self.report_id = report.id
        row = ReportCellRun(
            report_id=self.report_id,
            status=ReportRunStatus.RUNNING,
            total=TOTAL,
            heartbeat_at=db_now(-timedelta(seconds=20)),
        )
        db.add(row)
        db.commit()
        self.id = row.id
        if sidecar:
            write_report_outputs(
                self.project,
                self.report_id,
                {"cells": [{"hash": "old", "outputs": []} for _ in range(TOTAL)]},
            )

    def row(self) -> ReportCellRun:
        with new_session() as db:
            row = db.get(ReportCellRun, self.id)
            assert row is not None
            db.expunge(row)
            return row

    def cells(self) -> list[dict[str, Any]]:
        sidecar = read_report_outputs(self.project, self.report_id)
        assert sidecar is not None
        return sidecar["cells"]

    def token(self, job_id: uuid.UUID | None = None, kind: Any = "report_run") -> str:
        return mint_scoped_credential(
            self.user.id, self.project.id, job_id or self.id, kind=kind
        )


@pytest.fixture
def app(app_factory, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    app = app_factory(
        (reports_router, f"{API_V1_PREFIX}/reports"),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
    )
    bearer_identity(app, monkeypatch)
    return app


@pytest.fixture
def run(app: FastAPI, db: Session) -> _Run:
    return _Run(db)


def _push(
    app: FastAPI,
    run: _Run,
    *events: dict[str, Any],
    final: str | None = None,
    report_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
    token: str | None = None,
):
    return TestClient(app).post(
        PUSH.format(report_id or run.report_id, run_id or run.id),
        json={"events": list(events), "final": final},
        headers={"Authorization": f"Bearer {token or run.token(run_id)}"},
    )


def _ack(response: Any) -> tuple[int, bool]:
    assert response.status_code == 200, response.text
    body = response.json()
    return body["acked_seq"], body["cancel"]


def test_started_and_cell_events_land_on_the_row_and_sidecar(
    app: FastAPI, run: _Run
) -> None:
    ack = _push(app, run, _ev(1, "started", index=0), _cell(2, 0, "h0", "a"))

    assert _ack(ack) == (2, False)
    row = run.row()
    assert (row.current, row.cell_index, row.acked_seq) == (0, 1, 2)
    assert row.status == ReportRunStatus.RUNNING
    assert (utcnow() - row.heartbeat_at).total_seconds() < 10
    assert run.cells()[0] == {
        "hash": "h0",
        "outputs": [{"type": "stream", "text": "a"}],
    }
    assert run.cells()[1]["hash"] == "old"
    assert set(read_report_outputs(run.project, run.report_id) or {}) == {"cells"}


def test_a_duplicate_batch_acks_the_same_seq_and_leaves_the_sidecar(
    app: FastAPI, run: _Run
) -> None:
    _push(app, run, _cell(1, 0, "first"))
    again = _push(app, run, _cell(1, 0, "second"))

    assert _ack(again) == (1, False)
    assert run.cells()[0]["hash"] == "first"


def test_a_gapped_batch_acks_the_old_seq_and_folds_nothing(
    app: FastAPI, run: _Run
) -> None:
    response = _push(app, run, _cell(3, 0, "gap"))

    assert _ack(response) == (0, False)
    assert run.cells()[0]["hash"] == "old"
    assert run.row().cell_index == 0
    assert (utcnow() - run.row().heartbeat_at).total_seconds() < 10


def test_an_out_of_range_index_is_ignored(app: FastAPI, run: _Run) -> None:
    response = _push(
        app, run, _ev(1, "started", index=TOTAL), _cell(2, TOTAL), _cell(3, -1)
    )

    assert _ack(response) == (3, False)
    row = run.row()
    assert (row.current, row.cell_index) == (None, 0)
    assert [c["hash"] for c in run.cells()] == ["old"] * TOTAL


def test_unknown_events_are_ignored(app: FastAPI, run: _Run) -> None:
    assert _ack(_push(app, run, _ev(1, "mystery", index=0))) == (1, False)


@pytest.mark.parametrize(
    ("outcome", "status"),
    [
        ("done", ReportRunStatus.DONE),
        ("error", ReportRunStatus.ERROR),
        ("timeout", ReportRunStatus.TIMEOUT),
        ("weird", ReportRunStatus.ERROR),
    ],
)
def test_end_settles_the_row_and_a_later_batch_acks_with_cancel(
    app: FastAPI, run: _Run, outcome: str, status: ReportRunStatus
) -> None:
    response = _push(app, run, _ev(1, "end", outcome=outcome, detail="why"))

    assert _ack(response) == (1, True)
    row = run.row()
    assert (row.status, row.reason) == (status, "why")
    assert row.finished_at is not None

    later = _push(app, run, _cell(2, 0, "late"), final="complete")
    assert _ack(later) == (2, True)
    assert run.cells()[0]["hash"] == "old"
    assert run.row().acked_seq == 1


def test_a_long_end_detail_is_truncated_to_the_reason_column(
    app: FastAPI, run: _Run
) -> None:
    _push(app, run, _ev(1, "end", outcome="error", detail="x" * 4000))

    row = run.row()
    assert row.status == ReportRunStatus.ERROR
    assert row.reason == "x" * 500


def test_a_non_string_outcome_settles_error(app: FastAPI, run: _Run) -> None:
    _push(app, run, _ev(1, "end", outcome=["done"], detail="boom"))

    row = run.row()
    assert row.status == ReportRunStatus.ERROR
    assert row.reason == "boom"


def test_a_non_string_detail_leaves_no_reason(app: FastAPI, run: _Run) -> None:
    _push(app, run, _ev(1, "end", outcome="done", detail={"x": 1}))

    row = run.row()
    assert row.status == ReportRunStatus.DONE
    assert row.reason is None


def test_events_after_an_end_in_one_batch_are_not_folded(
    app: FastAPI, run: _Run
) -> None:
    _push(app, run, _ev(1, "end", outcome="done", detail=None), _cell(2, 0, "late"))

    assert run.cells()[0]["hash"] == "old"
    assert run.row().cell_index == 0


def test_a_cell_beyond_the_sidecar_warns(
    app: FastAPI, run: _Run, caplog: pytest.LogCaptureFixture
) -> None:
    write_report_outputs(run.project, run.report_id, {"cells": []})

    with caplog.at_level(logging.WARNING):
        _push(app, run, _cell(1, 0))

    assert str(run.id) in caplog.text
    assert "beyond the sidecar" in caplog.text


def test_a_final_batch_without_end_settles_error(app: FastAPI, run: _Run) -> None:
    response = _push(app, run, _cell(1, 0), final="error")

    assert _ack(response) == (1, True)
    row = run.row()
    assert row.status == ReportRunStatus.ERROR
    assert row.reason == "The run ended without reporting an outcome"
    assert row.finished_at is not None


def test_a_final_cancelled_batch_settles_stopped(app: FastAPI, run: _Run) -> None:
    response = _push(app, run, final="cancelled")

    assert _ack(response) == (0, True)
    assert run.row().status == ReportRunStatus.STOPPED


def test_a_final_batch_leaves_an_end_settled_row_alone(app: FastAPI, run: _Run) -> None:
    _push(app, run, _ev(1, "end", outcome="done", detail=None), final="complete")

    row = run.row()
    assert (row.status, row.reason) == (ReportRunStatus.DONE, None)


def test_a_push_to_a_settled_row_is_dropped_and_acked_with_cancel(
    app: FastAPI, run: _Run
) -> None:
    with new_session() as db:
        row = db.get(ReportCellRun, run.id)
        assert row is not None
        row.status = ReportRunStatus.STOPPED
        row.acked_seq = 4
        db.commit()

    response = _push(app, run, _cell(5, 0, "late"), _cell(6, 1, "late"))

    assert _ack(response) == (6, True)
    assert run.row().acked_seq == 4
    assert run.cells()[0]["hash"] == "old"


def test_a_deleted_row_or_mismatched_report_answers_410(
    app: FastAPI, run: _Run
) -> None:
    other = uuid.uuid4()
    assert _push(app, run, report_id=other).status_code == 410

    with new_session() as db:
        db.delete(db.get(ReportCellRun, run.id))
        db.commit()
    assert _push(app, run).status_code == 410


def test_a_missing_sidecar_is_not_recreated_and_warns(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    run = _Run(db, sidecar=False)

    with caplog.at_level(logging.WARNING):
        response = _push(app, run, _cell(1, 0))

    assert _ack(response) == (1, False)
    assert not report_outputs_path(run.project, run.report_id).exists()
    assert str(run.id) in caplog.text
    assert run.row().cell_index == 1


def test_a_credential_for_another_run_is_refused(app: FastAPI, run: _Run) -> None:
    response = _push(app, run, token=run.token(uuid.uuid4()))

    assert response.status_code == 403
    assert run.row().acked_seq == 0


def test_a_turn_credential_is_refused(app: FastAPI, run: _Run) -> None:
    assert _push(app, run, token=run.token(kind="turn")).status_code == 403


def test_a_cookie_caller_is_refused(app: FastAPI, run: _Run) -> None:
    response = TestClient(app).post(
        PUSH.format(run.report_id, run.id), json={"events": []}
    )

    assert response.status_code == 403


def test_a_second_running_row_for_one_report_is_refused(engine_db: Session) -> None:
    user = add_user(engine_db)
    project = add_project(engine_db, user)
    report = Report(project_id=project.id, name="r")
    engine_db.add(report)
    engine_db.commit()

    def _row(status: ReportRunStatus) -> ReportCellRun:
        return ReportCellRun(
            report_id=report.id, status=status, total=1, heartbeat_at=db_now()
        )

    engine_db.add_all([_row(ReportRunStatus.RUNNING), _row(ReportRunStatus.DONE)])
    engine_db.commit()
    engine_db.add(_row(ReportRunStatus.RUNNING))
    with pytest.raises(IntegrityError):
        engine_db.commit()
    engine_db.rollback()
    assert len(engine_db.scalars(select(ReportCellRun)).all()) == 2
