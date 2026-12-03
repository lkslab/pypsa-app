"""Agent session routes: monitors and their delivery."""

import uuid
from datetime import UTC, datetime

from fastapi import FastAPI
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    BackendType,
    ComputeBackendRow,
    MonitorKind,
    MonitorState,
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    RunStatus,
)
from pypsa_app.backend.schemas.agent import (
    AgentSessionSummary,
    AgentSessionView,
    MonitorResponse,
)
from pypsa_app.backend.schemas.cost import CostBlock
from pypsa_app.backend.services.agent import monitors as monitors_module
from tests.backend.api.routes.agent.helpers import (
    AGENT_PREFIX,
    _add_project,
    _caller,
    _create_session,
    _session_row,
)
from tests.support.agent import capture_opened_turns


def _link_run(
    app: FastAPI,
    db: Session,
    session_id: str,
    *,
    status: RunStatus,
) -> Run:
    session = db.get(AgentSession, uuid.UUID(session_id))
    project = Project(name="p")
    project.members.append(
        ProjectMember(user_id=session.user_id, role=ProjectRole.OWNER)
    )
    db.add(project)
    db.flush()
    run = Run(
        id=uuid.uuid4(),
        backend_id=_add_backend(app, db).id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=status,
        agent_session_id=session.id,
    )
    db.add(run)
    db.commit()
    return run


def test_session_monitors_empty_without_armed_monitors(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    assert _session_row(agent_client, session_id)["monitors"] == []


def test_session_monitors_lists_run_and_task_ordered_by_arming_time(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    run = _link_run(agent_client.app, db, session_id, status=RunStatus.RUNNING)
    run_monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="cfg.yaml",
        message="watching the run",
    )
    clone_monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.CLONE,
        subject_id=uuid.uuid4(),
        name="workflow clone",
        message="watching the clone",
    )

    monitors = _session_row(agent_client, session_id)["monitors"]

    assert [m["id"] for m in monitors] == [str(run_monitor.id), str(clone_monitor.id)]
    assert monitors[0]["kind"] == "run"
    assert monitors[0]["subject_id"] == str(run.id)
    assert monitors[0]["run_status"] == "RUNNING"
    assert monitors[1]["kind"] == "clone"
    assert monitors[1]["run_status"] is None


def test_session_monitors_shows_a_fired_monitor_as_pending_until_delivered(
    agent_client, db: Session
) -> None:
    """A settled (fired/expired) monitor stays in the monitors list, with its
    settled state and ``settled_at``, until ``delivered_message_id`` is set --
    it disappears only once the resume turn's event message actually claims
    it, never merely on settling."""
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    run = _link_run(agent_client.app, db, session_id, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="cfg.yaml",
        message="watching the run",
    )
    monitor.state = MonitorState.FIRED
    monitor.settled_at = monitors_module.utcnow()
    db.commit()

    monitors = _session_row(agent_client, session_id)["monitors"]
    assert [m["id"] for m in monitors] == [str(monitor.id)]
    assert monitors[0]["state"] == "fired"
    assert monitors[0]["settled_at"] is not None

    monitor.delivered_message_id = uuid.uuid4()
    db.commit()

    assert _session_row(agent_client, session_id)["monitors"] == []


def test_post_message_delivers_a_fired_monitor_inline_and_clears_it(
    agent_client, app: FastAPI, db: Session, monkeypatch
) -> None:
    """A monitor fired before the user's next message must not wait on a
    resume turn that will never come: opening that turn claims it inline
    through `monitor_context`, stamping `delivered_message_id` with the new
    turn's own prompt row, so the outcome reaches the model right away and
    the monitor drops out of the session's `monitors` list for good instead
    of showing "pending" forever."""
    specs = capture_opened_turns(monkeypatch)

    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    run = _link_run(app, db, session_id, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="cfg.yaml",
        message="watching the run",
    )
    monitor.state = MonitorState.FIRED
    monitor.settled_at = monitors_module.utcnow()
    db.commit()
    assert _session_row(agent_client, session_id)["monitors"] != []

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages",
        json={"content": "what happened?"},
    )
    assert r.status_code == 200

    # The note delivery happened: the opened turn's own spec carried it.
    assert len(specs[0].monitors["notes"]) == 1
    assert str(run.id) in specs[0].monitors["notes"][0]

    assert (
        agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()["monitors"]
        == []
    )
    with new_session() as fresh:
        refreshed = fresh.get(AgentMonitor, monitor.id)
        assert refreshed is not None
        prompt_row = fresh.scalars(
            select(AgentMessage).where(
                AgentMessage.session_id == uuid.UUID(session_id),
                AgentMessage.role == "user",
            )
        ).one()
        assert refreshed.delivered_message_id == prompt_row.id


def test_session_monitors_drops_a_cleared_monitor(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    run = _link_run(agent_client.app, db, session_id, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="cfg.yaml",
        message="watching the run",
    )
    monitor.state = MonitorState.CLEARED
    monitor.settled_at = monitors_module.utcnow()
    db.commit()

    assert _session_row(agent_client, session_id)["monitors"] == []


def test_agent_session_summary_model_validate_does_not_select_monitor_rows(
    agent_client, db: Session
) -> None:
    """``model_validate(session)`` must never touch (and so never lazy-load)
    ``AgentSession.monitor_rows``. An earlier fix routed the field through a
    ``mode="before"`` validator that discarded the rows only after
    ``from_attributes`` had already loaded them, one query per session in
    ``list_sessions``.
    """
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="a.yaml",
        message="watching",
    )
    db.expire_all()
    fresh = db.get(AgentSession, uuid.UUID(session_id))

    statements: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        AgentSessionSummary.model_validate(fresh)
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert not any("agent_monitors" in s for s in statements)


def test_agent_session_view_explicit_monitors_kwarg_survives_validation() -> None:
    """A direct construction with ``monitors=[...]`` must keep the value, the
    field name carries no alias or before-validator that could silently
    empty it, unlike the earlier (buggy) fix for the ORM name collision.
    """
    monitor = MonitorResponse(
        id=uuid.uuid4(),
        kind="run",
        subject_id=uuid.uuid4(),
        name="a.yaml",
        state="armed",
        started_at=datetime.now(UTC),
    )

    response = AgentSessionView(
        seq="0-0",
        id=uuid.uuid4(),
        name="s",
        model=None,
        project_id=uuid.uuid4(),
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        monitors=[monitor],
        cost=CostBlock(amount=0, currency="EUR", unpriced=[]),
    )

    assert response.monitors == [monitor]


# --- back-channel run endpoints -------------------------------------------


def _add_backend(app: FastAPI, db: Session, name: str = "local") -> ComputeBackendRow:
    b = ComputeBackendRow(name=name, type=BackendType.SLURM_SSH)
    db.add(b)
    db.commit()
    return b
