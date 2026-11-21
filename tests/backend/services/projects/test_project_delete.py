"""Deleting a project leaves no orphan row and flags the live turn.

Runs over `engine_db`, so the cascade is the database's own on both engines.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import TYPE_CHECKING

from sqlalchemy import func, select

from pypsa_app.backend import jobs
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentRun,
    AgentSession,
    Feedback,
    Job,
    MessageStatus,
    MonitorKind,
    NetworkSourceVerdict,
    Project,
    ProjectMember,
    ProjectRole,
    Report,
    ReportCellRun,
    ReportRunStatus,
    Run,
    RunJob,
    RunJobStatus,
    RunStatus,
    SourceOrigin,
    Study,
    StudyRun,
    VerdictKind,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.projects import delete
from pypsa_app.backend.services.projects.project import create_project
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.callbacks import TaskQueue, record_callbacks
from tests.support.settings import settings_override
from tests.support.users import add_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session


def _count(db: Session, model: type, column, value: uuid.UUID) -> int:
    return (
        db.scalar(select(func.count()).select_from(model).where(column == value)) or 0
    )


async def test_delete_leaves_no_orphan_and_flags_the_live_turn(
    engine_db: Session, tmp_path: Path
) -> None:
    db = engine_db
    settings_override(mode="server", projects_root=str(tmp_path / "p"))
    owner = add_user(db)
    project = create_project(db, owner, "doomed")
    pid = project.id
    root = project_dir(project)
    assert root.is_dir()

    run = Run(id=uuid.uuid4(), project_id=pid, workflow="wf")
    db.add(run)
    db.flush()
    db.add(
        RunJob(run_id=run.id, snakemake_job_id=1, rule="r", status=RunJobStatus.QUEUED)
    )
    report = Report(project_id=pid, name="rep", slug="rep")
    db.add(report)
    db.flush()
    cell_run = ReportCellRun(
        report_id=report.id, status=ReportRunStatus.RUNNING, total=1
    )
    session = AgentSession(user_id=owner.id, project_id=pid)
    # A partial unique index allows one open message per session.
    second_session = AgentSession(user_id=owner.id, project_id=pid)
    db.add_all([cell_run, session, second_session])
    db.flush()
    streaming = AgentMessage(
        session_id=session.id, role="assistant", status=MessageStatus.STREAMING
    )
    queued = AgentMessage(
        session_id=second_session.id, role="user", status=MessageStatus.QUEUED
    )
    db.add_all([streaming, queued])
    db.flush()
    monitor = AgentMonitor(
        session_id=session.id,
        subject_id=run.id,
        kind=MonitorKind.RUN,
        name="m",
        message="watch",
    )
    agent_run = AgentRun(
        session_id=session.id,
        message_id=streaming.id,
        agent="a",
        input={},
        status="running",
        started_at=utcnow(),
    )
    study = Study(project_id=pid, session_id=session.id)
    db.add_all([monitor, agent_run, study])
    db.flush()
    study_run = StudyRun(
        run_id=run.id, study_id=study.id, bundle={}, verify=[], submitted_at=utcnow()
    )
    verdict = NetworkSourceVerdict(
        project_id=pid,
        path="a.nc",
        size=1,
        mtime_ns=1,
        kind=VerdictKind.FAILED,
        origin=SourceOrigin.UPLOAD,
    )
    clone_job = jobs.enqueue(db, "clone", pid, group_key=f"project:{pid}")
    held_job = jobs.enqueue(db, "turn", streaming.id, group_key=None)
    held_job.claimed_by = uuid.uuid4()
    held_job.lease_until = utcnow() + dt.timedelta(hours=1)
    unheld_job = jobs.enqueue(db, "turn", queued.id, group_key=None)
    cell_job = jobs.enqueue(db, "cell_run", cell_run.id, group_key=None)
    feedback = Feedback(user_id=owner.id, kind="rating", message_id=streaming.id)
    db.add_all([study_run, verdict, feedback])
    db.commit()
    held_id, unheld_id = held_job.id, unheld_job.id
    cell_job_id, clone_job_id = cell_job.id, clone_job.id
    child_ids = {
        Run: run.id,
        Report: report.id,
        ReportCellRun: cell_run.id,
        AgentSession: session.id,
        AgentMonitor: monitor.id,
        AgentRun: agent_run.id,
        Study: study.id,
    }
    run_id, report_id, feedback_id = run.id, report.id, feedback.id
    message_ids = [streaming.id, queued.id]
    session_ids = [session.id, second_session.id]

    result = await delete.delete_project(
        db,
        editor_access(project, owner, ProjectRole.OWNER),
        add_task=lambda *_a, **_k: None,
    )
    db.expire_all()

    assert result.message == "Project deleted"
    assert _count(db, Project, Project.id, pid) == 0
    assert _count(db, ProjectMember, ProjectMember.project_id, pid) == 0
    assert _count(db, Run, Run.project_id, pid) == 0
    assert _count(db, Report, Report.project_id, pid) == 0
    assert _count(db, AgentSession, AgentSession.project_id, pid) == 0
    assert _count(db, Study, Study.project_id, pid) == 0
    assert _count(db, NetworkSourceVerdict, NetworkSourceVerdict.project_id, pid) == 0
    for model, child_id in child_ids.items():
        assert _count(db, model, model.id, child_id) == 0, model.__name__
    assert _count(db, RunJob, RunJob.run_id, run_id) == 0
    assert _count(db, StudyRun, StudyRun.run_id, run_id) == 0
    assert _count(db, ReportCellRun, ReportCellRun.report_id, report_id) == 0
    for message_id in message_ids:
        assert _count(db, AgentMessage, AgentMessage.id, message_id) == 0
    for session_id in session_ids:
        assert _count(db, AgentSession, AgentSession.id, session_id) == 0
        assert _count(db, AgentMessage, AgentMessage.session_id, session_id) == 0
        assert _count(db, AgentMonitor, AgentMonitor.session_id, session_id) == 0
        assert _count(db, AgentRun, AgentRun.session_id, session_id) == 0

    kept = db.get(Feedback, feedback_id)
    assert kept is not None
    assert kept.message_id is None

    held = db.get(Job, held_id)
    assert held is not None
    assert held.cancel_requested is True
    assert held.done_at is None
    for job_id in (unheld_id, cell_job_id, clone_job_id):
        job = db.get(Job, job_id)
        assert job is not None
        assert job.done_at is not None
    assert not root.exists()


async def test_delete_queues_one_callback_per_active_run(
    db: Session, tmp_path: Path
) -> None:
    settings_override(mode="server", projects_root=str(tmp_path / "p"))
    recorder = record_callbacks()
    owner = add_user(db)
    project = create_project(db, owner, "doomed")
    runs = {
        status: Run(
            id=uuid.uuid4(),
            project_id=project.id,
            workflow="wf",
            status=status,
            callback_url=f"https://example.invalid/{status.value}",
        )
        for status in (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.COMPLETED)
    }
    db.add_all(runs.values())
    db.commit()
    active_ids = {str(runs[RunStatus.QUEUED].id), str(runs[RunStatus.RUNNING].id)}
    queue = TaskQueue()

    await delete.delete_project(
        db,
        editor_access(project, owner, ProjectRole.OWNER),
        add_task=queue.add_task,
    )
    await queue.run()

    assert sorted(pending.payload["run_id"] for pending in recorder.sent) == sorted(
        active_ids
    )
    assert {pending.payload["status"] for pending in recorder.sent} == {"CANCELLED"}
