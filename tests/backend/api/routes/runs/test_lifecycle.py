"""Run routes: error and failed_job, logs, cancel and delete."""

import threading
import uuid
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import claim_job
from pypsa_app.backend.models import (
    Meter,
    Project,
    Run,
    RunJob,
    RunJobCache,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
)
from pypsa_app.backend.services.metering import record_usage
from pypsa_app.backend.services.runs import logs, storage
from runner.models import JobStatusResponse
from tests.backend.api.routes.runs.helpers import (
    _add_hpc_backend,
    add_local_backend,
    add_run,
    captured_statements,
)
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.log_polls import LogPolls
from tests.support.users import (
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)

# --- error/failed_job, app-side logs, jobs, cancel, delete ---------------


def test_get_run_carries_error_and_failed_job_for_a_run_with_a_failed_job_row(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    run.error = "solve_network failed"
    db.commit()
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="solve_network",
            status=RunJobStatus.FAILED,
            error_message="it broke",
        )
    )
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["error"] == "solve_network failed"
    assert body["failed_job"]["snakemake_job_id"] == 1
    assert body["failed_job"]["rule"] == "solve_network"
    assert body["failed_job"]["error_message"] == "it broke"


def test_get_run_error_and_failed_job_are_null_by_default(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["error"] is None
    assert body["failed_job"] is None


def test_get_run_carries_its_cost_and_zero_when_fresh(
    app: FastAPI, db: Session
) -> None:
    admin = admin_user(db)
    project = add_project(db, admin)
    run = add_run(db, project)
    res = TestClient(app).get(f"/runs/{run.id}")
    assert res.json()["cost"] == {"amount": 0, "currency": "EUR", "unpriced": []}

    record_usage(
        db,
        user_id=admin.id,
        project_id=project.id,
        meter=Meter.COMPUTE,
        resource="slurm",
        unit="core_second",
        quantity=Decimal(100),
        unit_price=Decimal(0),
        source_kind="run",
        source_id=str(run.id),
    )
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.json()["cost"] == {"amount": 0, "currency": "EUR", "unpriced": ["slurm"]}


def test_get_run_jobs_returns_rows_aggregates_and_rulegraph(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    run.rulegraph = {"nodes": ["solve_network"]}
    db.commit()
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="solve_network",
            status=RunJobStatus.COMPLETED,
            wall_seconds=1.5,
            cache=RunJobCache.HIT,
            reason="Rule solve_network",
            outputs=["results/a.nc"],
        )
    )
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=2,
            rule="solve_network",
            status=RunJobStatus.FAILED,
            cache=RunJobCache.STORED,
            inputs=["results/a.nc"],
        )
    )
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}/jobs")

    assert res.status_code == 200
    body = res.json()
    assert [j["snakemake_job_id"] for j in body["jobs"]] == [1, 2]
    assert body["jobs"][0]["cache"] == "HIT"
    assert body["jobs"][0]["reason"] == "Rule solve_network"
    assert body["jobs"][1]["cache"] == "STORED"
    assert body["jobs"][1]["reason"] is None
    assert [j["upstream"] for j in body["jobs"]] == [[], [1]]
    assert body["jobs"][0]["inputs"] == []
    assert body["jobs"][0]["outputs"] == ["results/a.nc"]
    assert body["jobs"][1]["inputs"] == ["results/a.nc"]
    assert all(
        not p.startswith("/")
        for j in body["jobs"]
        for p in (*j["inputs"], *j["outputs"])
    )
    assert len(body["rules"]) == 1
    assert body["rules"][0]["rule"] == "solve_network"
    assert body["rules"][0]["jobs"] == 2
    assert body["rules"][0]["completed"] == 1
    assert body["rules"][0]["failed"] == 1
    assert body["rules"][0]["cached"] == 1
    assert body["rulegraph"] == {"nodes": ["solve_network"]}


def test_get_run_jobs_404s_for_a_strangers_run(app: FastAPI, db: Session) -> None:
    project = add_project(db, add_user(db))
    run = add_run(db, project)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/runs/{run.id}/jobs")

    assert res.status_code == 404


def test_run_logs_sse_yields_one_frame_per_line_and_ends_done_on_terminal_row(
    app: FastAPI, db: Session
) -> None:
    """Only the app-side console log and the row's own terminal status are read, with no
    backend and no job id.
    """
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    storage.append_console(run.id, "line one\nline two\n")

    res = TestClient(app).get(f"/runs/{run.id}/logs")

    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/event-stream")
    body = res.text
    assert 'data: {"n":1,"text":"line one","job":null,"error":false}\n\n' in body
    assert 'data: {"n":2,"text":"line two","job":null,"error":false}\n\n' in body
    assert body.endswith("event: done\ndata: \n\n")


def test_run_logs_text_format_returns_the_file_content(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    storage.append_console(run.id, "line one\nline two\n")

    res = TestClient(app).get(f"/runs/{run.id}/logs", params={"format": "text"})

    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/plain")
    assert res.text == "line one\nline two\n"


def test_run_logs_json_format_returns_the_tagged_lines(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    storage.append_console(run.id, "rule a:\n    jobid: 2\nplain\n")

    res = TestClient(app).get(f"/runs/{run.id}/logs", params={"format": "json"})

    assert res.status_code == 200
    assert res.json() == [
        {"n": 1, "text": "rule a:", "job": 2, "error": False},
        {"n": 2, "text": "    jobid: 2", "job": 2, "error": False},
        {"n": 3, "text": "plain", "job": None, "error": False},
    ]


def test_run_logs_on_a_running_row_with_an_empty_file_ends_once_flipped_terminal(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that has not launched yet (nothing in its log) streams nothing
    until its row turns terminal, then ends — proof the log route needs no
    job id at all to know when to stop."""
    monkeypatch.setattr(logs, "LOG_POLL_INTERVAL", 0.01)
    polls = LogPolls(monkeypatch)
    project = add_project(db, admin_user(db))
    run = add_run(db, project, status=RunStatus.RUNNING)
    run_id = run.id

    def _flip() -> None:
        polls.wait(1)
        with new_session() as s:
            row = s.get(Run, run_id)
            row.status = RunStatus.COMPLETED
            s.commit()

    threading.Thread(target=_flip, daemon=True).start()

    res = TestClient(app).get(f"/runs/{run_id}/logs")

    assert res.status_code == 200
    assert res.text == "event: done\ndata: \n\n"


def add_non_terminal_local_run(app: FastAPI, db: Session, project: Project) -> Run:
    """A RUNNING run on the local backend with its job open."""
    run = Run(
        id=uuid.uuid4(),
        backend_id=add_local_backend(app, db).id,
        project_id=project.id,
        workflow="https://example.invalid/wf",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    jobs.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    return run


def test_local_run_cancel_marks_row_cancelled(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_non_terminal_local_run(app, db, project)

    res = TestClient(app).post(f"/runs/{run.id}/cancel")

    assert res.status_code == 200
    db.refresh(run)
    assert run.status == RunStatus.CANCELLED
    # A cancelled QUEUED run never reached the run job's terminal write, so the
    # route itself stamps completed_at.
    assert run.completed_at is not None


def test_cancel_reads_no_job_rows(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_non_terminal_local_run(app, db, project)
    _add_job_rows(db, run.id, 5)

    with captured_statements() as statements:
        res = TestClient(app).post(f"/runs/{run.id}/cancel")

    assert res.status_code == 200
    assert statements.touching("run_jobs") == []


def test_cancel_of_a_claimed_run_sets_the_flag_and_reports_cancelling(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_non_terminal_local_run(app, db, project)
    assert claim_job(db, kinds=("run",), claimed_by=uuid.uuid4()) is not None
    db.commit()
    client = TestClient(app)
    assert client.get(f"/runs/{run.id}").json()["cancelling"] is False

    res = client.post(f"/runs/{run.id}/cancel")

    assert res.status_code == 200
    assert res.json()["message"] == "Run cancellation requested"
    body = client.get(f"/runs/{run.id}").json()
    assert body["status"] == "RUNNING"
    assert body["cancelling"] is True


def test_local_run_delete_of_a_non_terminal_run_closes_its_job(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_non_terminal_local_run(app, db, project)
    run_id = run.id

    res = TestClient(app).delete(f"/runs/{run_id}")

    assert res.status_code == 200
    with new_session() as session:
        assert session.get(Run, run_id) is None
        assert jobs.open_job(session, "run", run_id) is None


def test_cancel_calls_the_compute_backend_and_fires_the_callback_once(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services.runs import callback as callback_module

    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        callback_module, "_post", lambda url, payload: calls.append((url, payload))
    )
    project = add_project(db, admin_user(db))
    b = _add_hpc_backend(db)
    fake = install_fake_backend(
        FakeComputeBackend(statuses=[JobStatusResponse(job_id="x", state="running")]),
    )
    run = Run(
        id=uuid.uuid4(),
        backend_id=b.id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
        callback_url="https://example.invalid/hook",
    )
    db.add(run)
    db.commit()

    res = TestClient(app).post(f"/runs/{run.id}/cancel")

    assert res.status_code == 200
    db.refresh(run)
    assert run.status == RunStatus.CANCELLED
    assert run.completed_at is not None
    assert fake.cancelled == [str(run.id)]
    assert len(calls) == 1
    assert calls[0][1]["status"] == "CANCELLED"


def test_delete_of_an_active_run_fires_the_callback_once(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services.runs import callback as callback_module

    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        callback_module, "_post", lambda url, payload: calls.append((url, payload))
    )
    project = add_project(db, admin_user(db))
    b = _add_hpc_backend(db)
    install_fake_backend(FakeComputeBackend())
    run = Run(
        id=uuid.uuid4(),
        backend_id=b.id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
        callback_url="https://example.invalid/hook",
    )
    db.add(run)
    db.commit()
    run_id = run.id

    res = TestClient(app).delete(f"/runs/{run_id}")

    assert res.status_code == 200
    assert calls == [
        (
            "https://example.invalid/hook",
            {"run_id": str(run_id), "status": "CANCELLED"},
        )
    ]


def test_delete_calls_the_backend_removes_job_rows_and_storage(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, admin_user(db))
    b = _add_hpc_backend(db)
    fake = install_fake_backend(
        FakeComputeBackend(
            statuses=[JobStatusResponse(job_id="x", state="exited", exit_code=0)]
        ),
    )
    run = Run(
        id=uuid.uuid4(),
        backend_id=b.id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()
    run_id = run.id
    db.add(
        RunJob(
            run_id=run_id,
            snakemake_job_id=1,
            rule="solve",
            status=RunJobStatus.COMPLETED,
        )
    )
    db.commit()
    storage.append_console(run_id, "hello\n")
    storage_dir = storage.run_dir(run_id)
    assert storage_dir.is_dir()

    res = TestClient(app).delete(f"/runs/{run_id}")

    assert res.status_code == 200
    assert fake.deleted == [str(run_id)]
    with new_session() as s:
        assert s.get(Run, run_id) is None
        assert s.scalars(select(RunJob).where(RunJob.run_id == run_id)).all() == []
    assert not storage_dir.exists()


def _add_job_rows(db: Session, run_id: uuid.UUID, count: int) -> None:
    for jobid in range(count):
        db.add(
            RunJob(
                run_id=run_id,
                snakemake_job_id=jobid,
                rule="solve",
                status=RunJobStatus.FAILED if jobid == 0 else RunJobStatus.COMPLETED,
            )
        )
    db.commit()


def _job_row_count(run_id: uuid.UUID) -> int:
    with new_session() as s:
        return len(s.scalars(select(RunJob).where(RunJob.run_id == run_id)).all())


def test_delete_of_a_terminal_run_with_many_job_rows_leaves_none(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    run_id = run.id
    _add_job_rows(db, run_id, 20)
    assert _job_row_count(run_id) == 20

    with captured_statements() as statements:
        res = TestClient(app).delete(f"/runs/{run_id}")

    assert res.status_code == 200
    # The rows go through the schema's ON DELETE CASCADE, not one ORM DELETE each.
    assert statements.touching("run_jobs") == []
    assert _job_row_count(run_id) == 0


def test_delete_of_an_active_run_with_job_rows_leaves_none(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_non_terminal_local_run(app, db, project)
    run_id = run.id
    _add_job_rows(db, run_id, 5)

    res = TestClient(app).delete(f"/runs/{run_id}")

    assert res.status_code == 200
    with new_session() as s:
        assert s.get(Run, run_id) is None
    assert _job_row_count(run_id) == 0


def test_run_and_jobs_bodies_carry_the_cause_fields(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="solve_network",
            status=RunJobStatus.FAILED,
            scheduler_job_id="5346061",
            cause_class=RunJobCauseClass.RESOURCE_KILL,
            cause="slurmstepd: oom_kill",
        )
    )
    db.commit()
    client = TestClient(app)

    failed = client.get(f"/runs/{run.id}").json()["failed_job"]
    (job,) = client.get(f"/runs/{run.id}/jobs").json()["jobs"]

    for body in (failed, job):
        assert body["scheduler_job_id"] == "5346061"
        assert body["cause_class"] == "resource-kill"
        assert body["cause"] == "slurmstepd: oom_kill"
