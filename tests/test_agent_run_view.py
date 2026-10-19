"""`build_run_view`: a run's status, live jobs and console tail as the assistant
reads them."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy.orm import object_session

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.models import Run, RunJob, RunJobStatus, RunStatus
from pypsa_app.backend.services.agent.run_view import build_run_view
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.failures import STATUS_TRACEBACK_MAX_CHARS
from tests.helpers.agent_monitors import add_run, add_session
from tests.helpers.users import add_project, add_user

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any

    import pytest
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Project


def _setup(db: Session) -> tuple[AgentSession, Project]:
    user = add_user(db)
    project = add_project(db, user)
    return add_session(db, user, project), project


def _view(run: Run, session: AgentSession, log_lines: int = 0) -> dict[str, Any]:
    db = object_session(run)
    assert db is not None
    view = build_run_view(db, run, session_id=session.id, log_lines=log_lines)
    return view.model_dump(mode="json")


def _run(db: Session, session: AgentSession, project: Project, **fields: Any) -> Run:
    run = Run(
        id=uuid.uuid4(),
        agent_session_id=session.id,
        project_id=project.id,
        workflow="x",
        **fields,
    )
    db.add(run)
    db.commit()
    return run


def test_the_view_reads_the_row(engine_db: Session) -> None:
    session, project = _setup(engine_db)
    run = _run(
        engine_db,
        session,
        project,
        configfile="config/a.yaml",
        status=RunStatus.RUNNING,
        jobs_finished=3,
        total_job_count=10,
    )

    assert _view(run, session) == {
        "run_id": str(run.id),
        "status": "RUNNING",
        "kind": "study",
        "cancelling": False,
        "configfile": "config/a.yaml",
        "exit_code": None,
        "jobs_finished": 3,
        "total_job_count": 10,
        "completed_at": None,
        "model": None,
        "submission": None,
        "scenarios": [],
        "verdict": None,
        "failed_scenarios": [],
        "scenarios_file": None,
        "shared_resources": None,
        "staged_files": [],
        "status_reason": None,
        "telemetry_missing": None,
        "error": None,
        "failed_job": None,
        "failed_jobs": [],
        "running_jobs": [],
        "recent_jobs": [],
        "log_tail": None,
        "dispatched_by_session": True,
        "ref": f':run{{id="{run.id}"}}',
    }


def test_the_view_carries_telemetry_missing(engine_db: Session) -> None:
    session, project = _setup(engine_db)
    run = _run(
        engine_db, session, project, status=RunStatus.COMPLETED, telemetry_missing=True
    )

    assert _view(run, session)["telemetry_missing"] is True


def test_the_view_carries_status_reason_error_and_failed_job(
    engine_db: Session,
) -> None:
    session, project = _setup(engine_db)
    run = _run(
        engine_db,
        session,
        project,
        status=RunStatus.FAILED,
        error="solve_network failed",
        status_reason="The run exceeded the maximum allowed duration and was stopped",
    )
    engine_db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="solve_network",
            status=RunJobStatus.FAILED,
            error_message="boom",
        )
    )
    engine_db.commit()
    engine_db.refresh(run)

    body = _view(run, session)

    assert body["status_reason"] == (
        "The run exceeded the maximum allowed duration and was stopped"
    )
    assert body["error"] == "solve_network failed"
    assert body["failed_job"]["snakemake_job_id"] == 1
    assert body["failed_job"]["rule"] == "solve_network"
    assert body["failed_job"]["error_message"] == "boom"


def test_the_view_lists_every_failed_job_capped(engine_db: Session) -> None:
    session, project = _setup(engine_db)
    run = _run(engine_db, session, project, status=RunStatus.FAILED)
    traceback = (
        "x" * (STATUS_TRACEBACK_MAX_CHARS + 1000)
        + "\nFileExistsError: [Errno 17] File exists"
    )
    engine_db.add_all(
        RunJob(
            run_id=run.id,
            snakemake_job_id=jobid,
            rule="base_network",
            wildcards={"clusters": 37},
            status=RunJobStatus.FAILED,
            error_message="FileExistsError: [Errno 17] File exists\nError in rule",
            traceback=traceback,
            log_path=f"logs/base_{jobid}.log",
            finished_at=datetime(2025, 1, 1, 10, 0, jobid),  # noqa: DTZ001
        )
        for jobid in range(25)
    )
    engine_db.commit()
    engine_db.refresh(run)

    body = _view(run, session)

    assert body["failed_job"]["snakemake_job_id"] == 0
    failed = body["failed_jobs"]
    assert [job["snakemake_job_id"] for job in failed] == list(range(20))
    first = failed[0]
    assert first["rule"] == "base_network"
    assert first["wildcards"] == {"clusters": 37}
    assert first["error_message"].startswith("FileExistsError")
    assert first["log_path"] == "logs/base_0.log"
    assert len(first["traceback"]) == STATUS_TRACEBACK_MAX_CHARS
    assert first["traceback"].endswith("FileExistsError: [Errno 17] File exists")


def test_the_view_lists_running_jobs_oldest_first(engine_db: Session) -> None:
    session, project = _setup(engine_db)
    run = _run(engine_db, session, project, status=RunStatus.RUNNING)
    started = datetime(2025, 1, 1, 10, 0, 0)  # noqa: DTZ001
    engine_db.add_all(
        [
            RunJob(
                run_id=run.id,
                snakemake_job_id=2,
                rule="solve_network",
                wildcards={"clusters": 37},
                status=RunJobStatus.RUNNING,
                started_at=started,
            ),
            RunJob(
                run_id=run.id,
                snakemake_job_id=1,
                rule="base_network",
                status=RunJobStatus.RUNNING,
                started_at=started - timedelta(minutes=5),
            ),
            RunJob(run_id=run.id, snakemake_job_id=3, rule="queued_rule"),
        ]
    )
    engine_db.commit()
    engine_db.refresh(run)

    body = _view(run, session)

    assert [j["rule"] for j in body["running_jobs"]] == [
        "base_network",
        "solve_network",
    ]
    job = body["running_jobs"][1]
    assert job["snakemake_job_id"] == 2
    assert job["wildcards"] == {"clusters": 37}
    assert job["status"] == "RUNNING"
    assert job["started_at"] == started.isoformat()
    assert body["recent_jobs"] == []


def test_the_view_caps_recent_jobs_newest_first(engine_db: Session) -> None:
    session, project = _setup(engine_db)
    run = _run(engine_db, session, project, status=RunStatus.RUNNING)
    engine_db.add_all(
        RunJob(
            run_id=run.id,
            snakemake_job_id=jobid,
            rule="r",
            status=RunJobStatus.FAILED if jobid % 2 else RunJobStatus.COMPLETED,
            finished_at=datetime(2025, 1, 1, 10, 0, jobid),  # noqa: DTZ001
        )
        for jobid in range(15)
    )
    engine_db.commit()
    engine_db.refresh(run)

    body = _view(run, session)

    assert [j["snakemake_job_id"] for j in body["recent_jobs"]] == list(
        range(14, 4, -1)
    )


def test_the_view_tails_the_console_when_asked(
    engine_db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
    session, project = _setup(engine_db)
    run = _run(engine_db, session, project, status=RunStatus.RUNNING)

    assert _view(run, session, log_lines=3)["log_tail"] == ""

    storage.append_console(run.id, "".join(f"line {i}\n" for i in range(10)))

    assert _view(run, session)["log_tail"] is None
    tail = _view(run, session, log_lines=3)["log_tail"]
    assert tail.splitlines() == ["line 7", "line 8", "line 9"]


def test_a_run_another_session_or_the_ui_started_is_not_dispatched_by_this_one(
    engine_db: Session,
) -> None:
    session, project = _setup(engine_db)
    other = add_session(engine_db, add_user(engine_db), project)
    ui_run = add_run(engine_db, project=project, status=RunStatus.RUNNING)
    other_run = _run(engine_db, other, project, status=RunStatus.RUNNING)

    assert _view(ui_run, session)["dispatched_by_session"] is False
    assert _view(other_run, session)["dispatched_by_session"] is False
