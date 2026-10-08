"""The monitor state machine and delivery turn.

``evaluate_monitors``/``claim_deliveries`` (``services/agent/monitors.py``)
own arming, firing, expiring and claiming, while ``start_resume_turn``
(``services/agent/resume.py``) only carries a claimed ``Delivery`` into its
session as one event message and starts the turn. ``TurnRegistry.start`` is
faked so no real turn runs.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from prefect import flow
from prefect.client.orchestration import get_client
from prefect.client.schemas.objects import StateType
from prefect.states import State
from sqlalchemy import select

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.agent.turn_spec import TurnSpec

from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    MonitorKind,
    MonitorState,
    Project,
    Run,
    RunJob,
    RunJobStatus,
    RunStatus,
    User,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent import llm
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent import resume as resume_module
from pypsa_app.backend.services.agent import session as session_module
from pypsa_app.backend.services.agent import status as status_module
from pypsa_app.backend.services.agent.bundle import SettledBundleRun
from pypsa_app.backend.services.agent.monitors import Delivery
from pypsa_app.backend.services.agent.turn_open import open_interactive_turn
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.record import apply_events
from runner.events import parse_events
from runner.plugin.snakemake_logger_plugin_pypsa_app import (
    LogHandler,
    LogHandlerSettings,
)
from tests.helpers.agent_llm import seed_agent_models, stub_models_fetch
from tests.helpers.flows import new_flow_run
from tests.helpers.networks import add_network as _add_network_row
from tests.helpers.users import add_project, add_user


@pytest.fixture(autouse=True)
def _isolate_discovery(monkeypatch: pytest.MonkeyPatch):
    """Empty the discovery cache each side of a test and default the fetch to
    fail, so a `_make_ready` row counts as available with no real provider."""
    llm._discovery_cache.clear()
    stub_models_fetch(monkeypatch)
    yield
    llm._discovery_cache.clear()


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


def add_session(db: Session, user: User, project: Project) -> AgentSession:
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return session


def add_run(
    db: Session,
    *,
    project: Project,
    run_id: uuid.UUID | None = None,
    status: RunStatus = RunStatus.COMPLETED,
    exit_code: int | None = 0,
    kind: str = "study",
    configfile: str | None = None,
) -> Run:
    run = Run(
        id=run_id or uuid.uuid4(),
        project_id=project.id,
        workflow="pypsa-eur",
        status=status,
        exit_code=exit_code,
        kind=kind,
        configfile=configfile,
    )
    db.add(run)
    db.commit()
    return run


def add_message(
    db: Session,
    session: AgentSession,
    *,
    role: str = "assistant",
    status: str,
) -> AgentMessage:
    parts: dict[str, Any] = {"version": 1, "parts": []}
    message = AgentMessage(session_id=session.id, role=role, parts=parts, status=status)
    db.add(message)
    db.commit()
    return message


def add_network(db: Session, *, project: Project, run: Run, name: str):
    return _add_network_row(db, project, name=name, source_run_id=run.id)


def _capture_start_turn(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> list[TurnSpec]:
    calls: list[TurnSpec] = []
    monkeypatch.setattr(app.state.turns, "start", lambda spec: calls.append(spec))
    return calls


def _make_ready(db: Session) -> None:
    """Store a usable model config, the precondition `open_interactive_turn` checks
    (through `agent_capability`) before it will open a turn at all."""
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    seed_agent_models(db, "m1")


# --- arm_monitor -------------------------------------------------------------


def test_arm_monitor_is_idempotent_per_session_and_subject(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    subject_id = uuid.uuid4()

    first = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=subject_id,
        name="baseline",
        message="watching the run",
    )
    second = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=subject_id,
        name="baseline",
        message="watching the run again",
    )

    assert first.id == second.id
    with monitors_module.new_session() as fresh:
        assert fresh.query(AgentMonitor).count() == 1


def test_arm_monitor_timeout_above_cap_is_capped(app: FastAPI, db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)

    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="baseline",
        message="watching",
        timeout=timedelta(hours=5),
    )

    assert monitor.deadline is not None
    delta = monitor.deadline - monitors_module.utcnow()
    assert delta <= monitors_module.MONITOR_MAX_TIMEOUT
    assert delta > monitors_module.MONITOR_MAX_TIMEOUT - timedelta(minutes=1)


def test_arm_monitor_task_default_timeout_is_thirty_minutes(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)

    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.TASK,
        subject_id=uuid.uuid4(),
        name="workflow clone",
        message="watching",
    )

    assert monitor.deadline is not None
    delta = monitor.deadline - monitors_module.utcnow()
    assert delta <= monitors_module.TASK_DEFAULT_TIMEOUT
    assert delta > monitors_module.TASK_DEFAULT_TIMEOUT - timedelta(minutes=1)


def test_arm_monitor_run_without_timeout_has_no_deadline(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)

    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="baseline",
        message="watching",
    )

    assert monitor.deadline is None


# --- evaluate_monitors: run kind ---------------------------------------------
# A run monitor reads its subject's flow run too (to hold a settled row back
# until the flow has finalized), so these go through the Prefect harness.


@pytest.mark.prefect
@pytest.mark.parametrize(
    "status", [RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CRASHED]
)
async def test_evaluate_monitors_run_fires_on_terminal_status(
    app: FastAPI, db: Session, status: RunStatus
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=status, exit_code=3)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )

    await monitors_module.evaluate_monitors()

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["status"] == status.value
    assert monitor.outcome["exit_code"] == 3
    assert monitor.settled_at is not None


@pytest.mark.prefect
async def test_evaluate_monitors_run_waits_for_the_flow_to_finalize(
    app: FastAPI, db: Session
) -> None:
    """The row goes COMPLETED when the job exits; on a remote backend the
    outputs arrive with `finalize`, the flow's last task. The monitor holds
    until the flow run has ended, so the settlement reads pulled files."""
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    flow_run_id = new_flow_run(_noop_task_flow).id
    await _set_state(flow_run_id, StateType.RUNNING)
    run = add_run(db, project=project, run_id=flow_run_id, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )

    await monitors_module.evaluate_monitors()
    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED

    await _set_state(flow_run_id, StateType.COMPLETED)
    await monitors_module.evaluate_monitors()
    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["status"] == "COMPLETED"


@pytest.mark.prefect
async def test_evaluate_monitors_run_clears_on_cancelled(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.CANCELLED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )

    await monitors_module.evaluate_monitors()

    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED
    assert monitor.outcome == {"status": "CANCELLED"}


@pytest.mark.prefect
async def test_evaluate_monitors_run_clears_on_deleted_run(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="gone",
        message="watching",
    )

    await monitors_module.evaluate_monitors()

    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED
    assert monitor.outcome == {"status": "deleted"}


@pytest.mark.prefect
async def test_evaluate_monitors_run_without_deadline_never_expires(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )

    await monitors_module.evaluate_monitors()

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED


# --- evaluate_monitors: task kind ---------------------------------------------


@flow(name="test-monitor-task-success", persist_result=True)
def _success_flow() -> dict:
    return {
        "status": "success",
        "task_id": "x",
        "generated_at": None,
        "data": {"count": 3},
        "request": None,
        "error": None,
    }


@flow(name="test-monitor-task-success-uuid-request", persist_result=True)
def _success_flow_with_uuid_request() -> dict:
    """A flow result carrying a raw ``UUID``, the shape `_execute`'s
    un-dumped ``model_dump()`` used to leak into a persisted `TaskResult`
    before it always dumped with ``mode="json"``. Prefect's own result
    serializer accepts it fine; the app's JSON outcome column does not."""
    return {
        "status": "success",
        "task_id": "x",
        "generated_at": None,
        "data": None,
        "request": {"project_id": uuid.uuid4()},
        "error": None,
    }


@flow(name="test-monitor-task-error-result", persist_result=True)
def _error_result_flow() -> dict:
    return {
        "status": "error",
        "task_id": "x",
        "generated_at": None,
        "data": None,
        "request": None,
        "error": "internal task failure",
    }


@flow(name="test-monitor-task-raises", persist_result=True)
def _raising_flow() -> None:
    msg = "task blew up"
    raise ValueError(msg)


@flow(name="test-monitor-task-noop")
def _noop_task_flow() -> None:
    """Never actually run, only its flow-run id and forced state matter."""


async def _set_state(flow_run_id: uuid.UUID, state_type: StateType) -> None:
    async with get_client() as client:
        await client.set_flow_run_state(flow_run_id, State(type=state_type), force=True)


@pytest.mark.prefect
async def test_evaluate_monitors_task_fires_success(app: FastAPI, db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    state = _success_flow(return_state=True)
    subject_id = state.state_details.flow_run_id
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.TASK,
        subject_id=subject_id,
        name="workflow clone",
        message="watching",
    )

    await monitors_module.evaluate_monitors()

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["state"] == "SUCCESS"
    assert monitor.outcome["result"]["data"] == {"count": 3}


@pytest.mark.prefect
async def test_evaluate_monitors_task_fires_with_uuid_in_result_survives(
    app: FastAPI, db: Session
) -> None:
    """A raw ``UUID`` inside the flow result must not crash the whole
    ``evaluate_monitors`` batch at commit time (the live bug this guards
    against: one poisoned outcome failed the entire reconcile tick, forever,
    once any task monitor's subject succeeded). The monitor still fires, its
    outcome persists, and the id round-trips as a plain string."""
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    state = _success_flow_with_uuid_request(return_state=True)
    subject_id = state.state_details.flow_run_id
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.TASK,
        subject_id=subject_id,
        name="workflow clone",
        message="watching",
    )

    await monitors_module.evaluate_monitors()

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    project_id = monitor.outcome["result"]["request"]["project_id"]
    assert isinstance(project_id, str)
    assert uuid.UUID(project_id) is not None


@pytest.mark.prefect
async def test_evaluate_monitors_task_fires_as_failure_on_error_result(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    state = _error_result_flow(return_state=True)
    subject_id = state.state_details.flow_run_id
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.TASK,
        subject_id=subject_id,
        name="workflow clone",
        message="watching",
    )

    await monitors_module.evaluate_monitors()

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["state"] == "SUCCESS"
    assert monitor.outcome["result"]["status"] == "error"
    assert monitor.outcome["result"]["error"] == "internal task failure"


@pytest.mark.prefect
async def test_evaluate_monitors_task_fires_on_failure(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    state = _raising_flow(return_state=True)
    subject_id = state.state_details.flow_run_id
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.TASK,
        subject_id=subject_id,
        name="workflow clone",
        message="watching",
    )

    await monitors_module.evaluate_monitors()

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["state"] == "FAILURE"
    assert "task blew up" in monitor.outcome["error"]


@pytest.mark.prefect
async def test_evaluate_monitors_task_clears_on_cancelled(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    subject_id = new_flow_run(_noop_task_flow).id
    await _set_state(subject_id, StateType.CANCELLED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.TASK,
        subject_id=subject_id,
        name="workflow clone",
        message="watching",
    )

    await monitors_module.evaluate_monitors()

    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED
    assert monitor.outcome == {"state": "REVOKED"}


@pytest.mark.prefect
async def test_evaluate_monitors_task_stays_armed_on_running(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    subject_id = new_flow_run(_noop_task_flow).id
    await _set_state(subject_id, StateType.RUNNING)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.TASK,
        subject_id=subject_id,
        name="workflow clone",
        message="watching",
    )

    await monitors_module.evaluate_monitors()

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED


@pytest.mark.prefect
async def test_evaluate_monitors_task_past_deadline_expires(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    subject_id = new_flow_run(_noop_task_flow).id
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.TASK,
        subject_id=subject_id,
        name="workflow clone",
        message="watching",
    )
    monitor.deadline = monitors_module.utcnow() - timedelta(seconds=1)
    db.commit()

    await monitors_module.evaluate_monitors()

    db.refresh(monitor)
    assert monitor.state == MonitorState.EXPIRED
    assert monitor.outcome["expired"] is True
    assert "state" in monitor.outcome
    assert monitor.settled_at is not None


# --- active_monitors: pending (settled, undelivered) monitors ---------------


def test_active_monitors_includes_a_fired_undelivered_monitor_as_pending(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.settled_at = monitors_module.utcnow()
    db.commit()

    by_session = monitors_module.active_monitors(db, [session.id])

    assert len(by_session[session.id]) == 1
    response = by_session[session.id][0]
    assert response.id == monitor.id
    assert response.state == "fired"
    assert response.settled_at == monitor.settled_at


def test_active_monitors_includes_an_expired_undelivered_monitor_as_pending(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )
    monitor.state = MonitorState.EXPIRED
    monitor.settled_at = monitors_module.utcnow()
    db.commit()

    by_session = monitors_module.active_monitors(db, [session.id])

    assert len(by_session[session.id]) == 1
    assert by_session[session.id][0].state == "expired"


def test_active_monitors_excludes_a_delivered_fired_monitor(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.settled_at = monitors_module.utcnow()
    monitor.delivered_message_id = uuid.uuid4()
    db.commit()

    assert monitors_module.active_monitors(db, [session.id]) == {}


def test_active_monitors_excludes_a_cleared_monitor(app: FastAPI, db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.CANCELLED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )
    monitor.state = MonitorState.CLEARED
    monitor.settled_at = monitors_module.utcnow()
    db.commit()

    assert monitors_module.active_monitors(db, [session.id]) == {}


# --- live_message_ids -------------------------------------------------------


def test_live_message_ids_maps_only_sessions_with_a_streaming_row(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    streaming_session = add_session(db, user, project)
    idle_session = add_session(db, user, project)
    complete_session = add_session(db, user, project)
    live_message = add_message(db, streaming_session, status="streaming")
    add_message(db, complete_session, status="complete")

    result = session_module.live_message_ids(
        db, [streaming_session.id, idle_session.id, complete_session.id]
    )

    assert result == {streaming_session.id: live_message.id}


def test_live_message_ids_empty_input_returns_empty_dict(db: Session) -> None:
    assert session_module.live_message_ids(db, []) == {}


# --- reset_delivered ---------------------------------------------------------


def test_reset_delivered_nulls_both_delivered_at_and_delivered_message_id(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.settled_at = monitors_module.utcnow()
    monitor.delivered_at = monitors_module.utcnow()
    monitor.delivered_message_id = uuid.uuid4()
    db.commit()

    monitors_module.reset_delivered(db, [monitor.id])
    db.commit()

    db.refresh(monitor)
    assert monitor.delivered_at is None
    assert monitor.delivered_message_id is None


# --- claim_deliveries ----------------------------------------------------


async def test_claim_deliveries_skips_streaming_session_then_claims_once_settled(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    message = add_message(db, session, status="streaming")
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )
    await monitors_module.evaluate_monitors()
    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED

    assert monitors_module.claim_deliveries() == []

    message.status = "complete"
    db.commit()

    deliveries = monitors_module.claim_deliveries()
    assert deliveries == [Delivery(session_id=session.id, monitor_ids=[monitor.id])]
    assert monitors_module.claim_deliveries() == []
    db.refresh(monitor)
    assert monitor.delivered_at is not None


async def test_claim_deliveries_does_not_claim_cleared_monitors(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.CANCELLED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )
    await monitors_module.evaluate_monitors()
    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED

    assert monitors_module.claim_deliveries() == []


# --- armed_subject_ids / clear_subject_monitors ---------------------------


def test_armed_subject_ids_returns_only_the_users_own_armed_subjects(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    other_user = add_user(db)
    other_project = add_project(db, other_user)
    other_session = add_session(db, other_user, other_project)

    armed_run = add_run(db, project=project, status=RunStatus.RUNNING)
    monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=armed_run.id,
        name="a.yaml",
        message="watching",
    )
    fired_run = add_run(db, project=project, status=RunStatus.COMPLETED)
    fired = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=fired_run.id,
        name="b.yaml",
        message="watching",
    )
    other_run = add_run(db, project=other_project, status=RunStatus.RUNNING)
    monitors_module.arm_monitor(
        db,
        session=other_session,
        kind=MonitorKind.RUN,
        subject_id=other_run.id,
        name="c.yaml",
        message="watching",
    )

    fired.state = MonitorState.FIRED
    fired.outcome = {"status": "COMPLETED", "exit_code": 0, "status_reason": None}
    fired.settled_at = monitors_module.utcnow()
    db.commit()

    result = monitors_module.armed_subject_ids(
        db,
        user=user,
        subject_ids=[armed_run.id, fired_run.id, other_run.id],
    )

    assert result == {armed_run.id}


def test_armed_subject_ids_empty_input_returns_empty_set_without_querying(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)

    assert monitors_module.armed_subject_ids(db, user=user, subject_ids=[]) == set()


def test_clear_subject_monitors_settles_armed_rows_across_sessions(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session_a = add_session(db, user, project)
    session_b = add_session(db, user, project)
    session_c = add_session(db, user, project)
    subject_id = uuid.uuid4()

    armed_a = monitors_module.arm_monitor(
        db,
        session=session_a,
        kind=MonitorKind.TASK,
        subject_id=subject_id,
        name="task",
        message="watching a",
    )
    armed_b = monitors_module.arm_monitor(
        db,
        session=session_b,
        kind=MonitorKind.TASK,
        subject_id=subject_id,
        name="task",
        message="watching b",
    )
    other_run = add_run(db, project=project, status=RunStatus.RUNNING)
    unrelated = monitors_module.arm_monitor(
        db,
        session=session_a,
        kind=MonitorKind.RUN,
        subject_id=other_run.id,
        name="a.yaml",
        message="watching unrelated",
    )
    already_settled = AgentMonitor(
        session_id=session_c.id,
        subject_id=subject_id,
        kind=MonitorKind.TASK,
        name="task",
        message="watching",
        state=MonitorState.CLEARED,
        outcome={"state": "REVOKED"},
        settled_at=monitors_module.utcnow(),
    )
    db.add(already_settled)
    db.commit()
    original_settled_at = already_settled.settled_at

    count = monitors_module.clear_subject_monitors(db, subject_id)
    db.commit()

    assert count == 2
    for monitor in (armed_a, armed_b):
        db.refresh(monitor)
        assert monitor.state == MonitorState.CLEARED
        assert monitor.outcome == {"state": "REVOKED"}
        assert monitor.settled_at is not None

    db.refresh(unrelated)
    assert unrelated.state == MonitorState.ARMED

    db.refresh(already_settled)
    assert already_settled.settled_at == original_settled_at


def test_clear_subject_monitors_no_armed_rows_returns_zero(
    app: FastAPI, db: Session
) -> None:
    count = monitors_module.clear_subject_monitors(db, uuid.uuid4())

    assert count == 0


# --- _ref_part ---------------------------------------------------------


def _monitor(
    *,
    kind: MonitorKind,
    state: MonitorState,
    outcome: dict[str, Any] | None,
    name: str = "widget",
    created_at: datetime | None = None,
    settled_at: datetime | None = None,
) -> AgentMonitor:
    return AgentMonitor(
        id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        subject_id=uuid.uuid4(),
        kind=kind,
        name=name,
        message="watching",
        state=state,
        outcome=outcome,
        created_at=created_at or datetime(2026, 1, 1, tzinfo=UTC),
        settled_at=settled_at,
    )


def test_ref_part_fired_task_success_yields_finished_status() -> None:
    created = datetime(2026, 1, 1, tzinfo=UTC)
    settled = datetime(2026, 1, 1, 0, 5, tzinfo=UTC)
    monitor = _monitor(
        kind=MonitorKind.TASK,
        state=MonitorState.FIRED,
        outcome={"state": "SUCCESS", "result": {"data": "ok"}},
        created_at=created,
        settled_at=settled,
    )

    part = resume_module._ref_part(monitor)

    assert part == {
        "type": "task-ref",
        "task_id": str(monitor.subject_id),
        "name": "widget",
        "status": "finished",
        "error": None,
        "started_at": created.isoformat(),
        "finished_at": settled.isoformat(),
    }


def test_ref_part_fired_task_failure_yields_failed_status_and_error() -> None:
    monitor = _monitor(
        kind=MonitorKind.TASK,
        state=MonitorState.FIRED,
        outcome={"state": "FAILURE", "error": "boom"},
        settled_at=datetime(2026, 1, 1, tzinfo=UTC),
    )

    part = resume_module._ref_part(monitor)

    assert part["status"] == "failed"
    assert part["error"] == "boom"


def test_ref_part_fired_task_result_error_status_also_yields_failed() -> None:
    """A task can also fail through its result payload's own status field,
    the same rule ``_task_outcome_text`` applies."""
    monitor = _monitor(
        kind=MonitorKind.TASK,
        state=MonitorState.FIRED,
        outcome={"state": "SUCCESS", "result": {"status": "error", "error": "nope"}},
        settled_at=datetime(2026, 1, 1, tzinfo=UTC),
    )

    part = resume_module._ref_part(monitor)

    assert part["status"] == "failed"
    assert part["error"] == "nope"


def test_ref_part_expired_task_yields_timed_out_status_and_finished_at() -> None:
    settled = datetime(2026, 1, 1, tzinfo=UTC)
    monitor = _monitor(
        kind=MonitorKind.TASK,
        state=MonitorState.EXPIRED,
        outcome={"expired": True, "state": "RUNNING"},
        settled_at=settled,
    )

    part = resume_module._ref_part(monitor)

    assert part["status"] == "timed_out"
    assert part["error"] is None
    assert part["finished_at"] == settled.isoformat()


def test_ref_part_run_monitor_yields_unchanged_run_ref_shape_in_every_state() -> None:
    cases = [
        (MonitorState.FIRED, {"status": "COMPLETED", "exit_code": 0}),
        (MonitorState.EXPIRED, {"expired": True, "status": "RUNNING"}),
        (MonitorState.CLEARED, {"status": "CANCELLED"}),
    ]
    for state, outcome in cases:
        monitor = _monitor(
            kind=MonitorKind.RUN, state=state, outcome=outcome, name="a.yaml"
        )

        part = resume_module._ref_part(monitor)

        assert part == {
            "type": "run-ref",
            "run_id": str(monitor.subject_id),
            "name": "a.yaml",
        }


# --- start_resume_turn ----------------------------------------------------


async def test_start_resume_turn_two_fired_monitors_one_event_one_turn(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run_a = add_run(
        db, project=project, status=RunStatus.COMPLETED, configfile="a.yaml"
    )
    run_b = add_run(db, project=project, status=RunStatus.FAILED, configfile="b.yaml")
    monitor_a = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run_a.id,
        name="a.yaml",
        message="watching a",
    )
    monitor_b = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run_b.id,
        name="b.yaml",
        message="watching b",
    )

    await monitors_module.evaluate_monitors()
    deliveries = monitors_module.claim_deliveries()
    assert len(deliveries) == 1
    delivery = deliveries[0]
    assert set(delivery.monitor_ids) == {monitor_a.id, monitor_b.id}

    await resume_module.start_resume_turn(delivery, app.state.turns)

    with_msgs = db.get(AgentSession, session.id)
    db.refresh(with_msgs)
    roles = [m.role for m in with_msgs.messages]
    assert roles == ["event", "assistant"]
    event_msg, assistant_msg = with_msgs.messages
    parts = event_msg.parts["parts"]
    text_parts = [p for p in parts if p["type"] == "text"]
    run_ref_parts = [p for p in parts if p["type"] == "run-ref"]
    assert len(text_parts) == 1
    event_text = text_parts[0]["text"]
    assert str(run_a.id) in event_text
    assert str(run_b.id) in event_text
    assert len(run_ref_parts) == 2
    assert {p["run_id"] for p in run_ref_parts} == {str(run_a.id), str(run_b.id)}
    assert assistant_msg.status == "streaming"
    assert len(calls) == 1
    assert calls[0].session_id == session.id
    assert calls[0].message_id == assistant_msg.id
    assert calls[0].study_type is None

    db.refresh(monitor_a)
    db.refresh(monitor_b)
    assert monitor_a.delivered_message_id == event_msg.id
    assert monitor_b.delivered_message_id == event_msg.id


async def test_start_resume_turn_threads_the_sessions_study_type(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tile the chat was opened from survives into the resumed turn."""
    calls = _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    session.study_type = "capacity-expansion"
    run = add_run(db, project=project, status=RunStatus.COMPLETED, configfile="a.yaml")
    monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching a",
    )
    db.commit()

    await monitors_module.evaluate_monitors()
    delivery = monitors_module.claim_deliveries()[0]

    await resume_module.start_resume_turn(delivery, app.state.turns)

    assert calls[0].study_type == "capacity-expansion"


async def test_start_resume_turn_session_gone_returns_without_writing(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _capture_start_turn(app, monkeypatch)
    delivery = Delivery(session_id=uuid.uuid4(), monitor_ids=[uuid.uuid4()])

    await resume_module.start_resume_turn(delivery, app.state.turns)

    assert calls == []
    assert db.query(AgentMessage).count() == 0


async def test_start_resume_turn_context_failure_leaves_unrelated_monitor_unclaimed(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``monitor_context`` claims settled monitors inline as it builds
    notes, committing only once it finishes the whole batch. A raise partway
    through must not let this delivery's own cleanup commit on top of that
    pending, unrelated claim, or that monitor is marked delivered with its
    outcome never actually carried anywhere."""
    calls = _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)

    target_run = add_run(db, project=project, status=RunStatus.COMPLETED)
    target = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=target_run.id,
        name="a.yaml",
        message="watching a",
    )
    await monitors_module.evaluate_monitors()
    deliveries = monitors_module.claim_deliveries()
    assert len(deliveries) == 1
    delivery = deliveries[0]
    assert delivery.monitor_ids == [target.id]

    # Settles after the claim above, so it is still undelivered (and thus a
    # monitor_context note candidate) when this delivery's turn is prepared.
    other_run = add_run(db, project=project, status=RunStatus.FAILED)
    other = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=other_run.id,
        name="b.yaml",
        message="watching b",
    )
    await monitors_module.evaluate_monitors()

    real_outcome_text = monitors_module.outcome_text

    def selective_boom(db_: Session, monitor: AgentMonitor) -> str:
        if monitor.id == other.id:
            msg = "boom"
            raise RuntimeError(msg)
        return real_outcome_text(db_, monitor)

    monkeypatch.setattr(monitors_module, "outcome_text", selective_boom)

    await resume_module.start_resume_turn(delivery, app.state.turns)

    assert calls == []
    with_msgs = db.get(AgentSession, session.id)
    db.refresh(with_msgs)
    assert [m.role for m in with_msgs.messages] == []

    refreshed_target = db.get(AgentMonitor, target.id)
    db.refresh(refreshed_target)
    assert refreshed_target.delivered_at is None
    refreshed_other = db.get(AgentMonitor, other.id)
    db.refresh(refreshed_other)
    assert refreshed_other.delivered_at is None


async def test_start_resume_turn_bails_and_unclaims_when_a_streaming_row_exists(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A user message that opened its own turn in the window between the
    claim and here must not collide with the resume turn: no event message
    is written, no turn is started, and the delivery un-claims so the
    outcome is redelivered on the next tick."""
    calls = _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )

    await monitors_module.evaluate_monitors()
    deliveries = monitors_module.claim_deliveries()
    assert len(deliveries) == 1
    delivery = deliveries[0]

    db.add(
        AgentMessage(
            session_id=session.id, role="assistant", parts={}, status="streaming"
        )
    )
    db.commit()

    await resume_module.start_resume_turn(delivery, app.state.turns)

    assert calls == []
    with_msgs = db.get(AgentSession, session.id)
    db.refresh(with_msgs)
    assert [m.role for m in with_msgs.messages] == ["assistant"]

    refreshed = db.get(AgentMonitor, monitor.id)
    db.refresh(refreshed)
    assert refreshed.delivered_at is None
    assert refreshed.delivered_message_id is None


# --- monitor_context / open_interactive_turn ------------------------------------------


async def test_open_interactive_turn_stamps_a_cleared_note_delivered(
    app: FastAPI, db: Session
) -> None:
    _make_ready(db)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    running = add_run(db, project=project, status=RunStatus.RUNNING)
    armed = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=running.id,
        name="a.yaml",
        message="watching a",
    )
    cancelled = add_run(db, project=project, status=RunStatus.CANCELLED)
    cleared = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=cancelled.id,
        name="b.yaml",
        message="watching b",
    )
    await monitors_module.evaluate_monitors()
    db.refresh(cleared)
    assert cleared.state == MonitorState.CLEARED
    assert cleared.delivered_at is None

    opened = open_interactive_turn(db, session, "hi", uuid.uuid4())

    assert opened.monitors["armed"] == [
        {
            "id": str(armed.id),
            "kind": "run",
            "subject_id": str(running.id),
            "name": "a.yaml",
            "started_at": armed.created_at.isoformat(),
            "deadline": None,
        }
    ]
    assert opened.monitors["notes"] == [monitors_module.outcome_text(db, cleared)]
    assert "Monitor" in opened.monitors["notes"][0]
    assert "cleared: CANCELLED" in opened.monitors["notes"][0]
    db.refresh(cleared)
    assert cleared.delivered_at is not None

    for message in session.messages:
        message.status = "complete"
    db.commit()

    opened_again = open_interactive_turn(db, session, "and now?", uuid.uuid4())

    assert opened_again.monitors["notes"] == []
    assert opened_again.monitors["armed"] == opened.monitors["armed"]


async def test_open_interactive_turn_deleted_run_note_says_deleted_not_cancelled(
    app: FastAPI, db: Session
) -> None:
    """A monitor cleared because its run row is gone must say so, not the
    generic "was cancelled" wording that used to cover every clear."""
    _make_ready(db)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="gone",
        message="watching",
    )
    await monitors_module.evaluate_monitors()
    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED
    assert monitor.outcome == {"status": "deleted"}

    opened = open_interactive_turn(db, session, "hi", uuid.uuid4())

    assert opened.monitors["notes"] == [monitors_module.outcome_text(db, monitor)]
    assert "deleted" in opened.monitors["notes"][0]
    assert "cancelled" not in opened.monitors["notes"][0]


def test_open_interactive_turn_leaves_armed_monitors_armed(
    app: FastAPI, db: Session
) -> None:
    """A user message never clears an armed monitor, only the tick does."""
    _make_ready(db)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )

    open_interactive_turn(db, session, "hi", uuid.uuid4())

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED
    assert monitor.delivered_at is None


async def test_open_interactive_turn_fired_monitor_becomes_a_note_not_redelivered(
    app: FastAPI, db: Session
) -> None:
    """A monitor the tick fired but never delivered (no live reconcile pass
    yet) still surfaces as a note the moment the user opens a turn, and the
    tick must not deliver it again afterward."""
    _make_ready(db)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )
    await monitors_module.evaluate_monitors()
    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.delivered_at is None

    opened = open_interactive_turn(db, session, "hi", uuid.uuid4())

    assert len(opened.monitors["notes"]) == 1
    assert opened.monitors["notes"][0] == monitors_module.outcome_text(db, monitor)
    db.refresh(monitor)
    assert monitor.delivered_at is not None

    for message in session.messages:
        message.status = "complete"
    db.commit()

    assert monitors_module.claim_deliveries() == []


def test_claim_delivered_is_atomic_second_call_loses_the_race(
    app: FastAPI, db: Session
) -> None:
    """The conditional UPDATE both `claim_deliveries` and `monitor_context`
    share, whichever writer reaches a settled row first claims it, the other
    gets `rowcount == 0` back and must not deliver it a second time."""
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )
    now = monitors_module.utcnow()

    first = monitors_module._claim_delivered(db, monitor.id, now)
    second = monitors_module._claim_delivered(db, monitor.id, now)
    db.commit()

    assert first is True
    assert second is False
    db.refresh(monitor)
    assert monitor.delivered_at is not None


async def test_claim_deliveries_skips_a_monitor_monitor_context_already_claimed(
    app: FastAPI, db: Session
) -> None:
    """Simulates the race directly, `monitor_context` (a turn opening) reaches
    a fired monitor first and claims it as a note, so the tick's
    `claim_deliveries` must not also deliver it. `monitor_context` itself only
    flushes. A caller commits, same as `open_spec` does around it in the real
    opening path."""
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )
    await monitors_module.evaluate_monitors()
    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED

    context = monitors_module.monitor_context(db, session, delivered_message_id=None)
    db.commit()
    assert context["notes"] == [monitors_module.outcome_text(db, monitor)]

    assert monitors_module.claim_deliveries() == []


async def test_start_resume_turn_monitors_lists_still_armed_excludes_claimed(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run_a = add_run(
        db, project=project, status=RunStatus.COMPLETED, configfile="a.yaml"
    )
    monitor_a = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run_a.id,
        name="a.yaml",
        message="watching a",
    )
    run_b = add_run(db, project=project, status=RunStatus.RUNNING, configfile="b.yaml")
    monitor_b = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run_b.id,
        name="b.yaml",
        message="watching b",
    )

    await monitors_module.evaluate_monitors()
    deliveries = monitors_module.claim_deliveries()
    assert len(deliveries) == 1
    delivery = deliveries[0]
    assert delivery.monitor_ids == [monitor_a.id]

    await resume_module.start_resume_turn(delivery, app.state.turns)

    assert len(calls) == 1
    monitors_ctx = calls[0].monitors
    assert monitors_ctx["notes"] == []
    assert [m["id"] for m in monitors_ctx["armed"]] == [str(monitor_b.id)]


# --- fired run text ------------------------------------------------------


def test_run_outcome_text_includes_networks_bundle_and_log_tail(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(
        db,
        project=project,
        status=RunStatus.FAILED,
        exit_code=1,
        kind="bundle",
        configfile="bundle.yaml",
    )
    net = add_network(db, project=project, run=run, name="base")
    storage.append_console(run.id, "line one\nboom: it failed\n")

    settled = SettledBundleRun(
        "Bundle verdict: pass\nManifest: runs/1/manifest.json (session artifact)",
        None,
    )
    handover_calls: list[uuid.UUID] = []

    def _fake_settle(_db: Session, _run: Run) -> SettledBundleRun:
        return settled

    def _fake_handover(_db: Session, run: Run, got: SettledBundleRun) -> str | None:
        assert got is settled
        handover_calls.append(run.id)
        return "Study complete: the network base is now in the project."

    monkeypatch.setattr(monitors_module, "settle_bundle_run", _fake_settle)
    monkeypatch.setattr(monitors_module, "complete_study", _fake_handover)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="bundle.yaml",
        message="watching",
    )

    monitor.state = MonitorState.FIRED
    monitor.outcome = {"status": "FAILED", "exit_code": 1, "status_reason": None}
    db.commit()

    text = monitors_module.outcome_text(db, monitor)

    assert net.name in text
    assert f':network{{id="{net.id}"}}' in text
    assert "Bundle verdict: pass" in text
    assert "Study complete: the network base is now in the project." in text
    assert handover_calls == [run.id]
    assert "boom: it failed" in text


def test_study_run_outcome_text_never_settles_a_bundle(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED, exit_code=0)

    def _boom(*_args: object, **_kwargs: object) -> SettledBundleRun:
        msg = "settle_bundle_run must not run for a study-kind run"
        raise AssertionError(msg)

    monkeypatch.setattr(monitors_module, "settle_bundle_run", _boom)
    monkeypatch.setattr(monitors_module, "complete_study", _boom)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="config.yaml",
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.outcome = {"status": "COMPLETED", "exit_code": 0, "status_reason": None}
    db.commit()

    text = monitors_module.outcome_text(db, monitor)

    assert "Bundle verdict" not in text
    assert f"Run {run.id} finished with status COMPLETED" in text


def test_run_outcome_text_log_tail_degrades_without_a_log_file(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.CRASHED, exit_code=None)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.outcome = {"status": "CRASHED", "exit_code": None, "status_reason": None}
    db.commit()

    text = monitors_module.outcome_text(db, monitor)

    assert "logs unavailable" in text


def _fired_run_monitor(db: Session, run: Run, session: AgentSession) -> AgentMonitor:
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.outcome = {"status": run.status.name, "exit_code": 1}
    db.commit()
    return monitor


_CACHE_TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "/env/snakemake/caching/local.py", line 118, in fetch\n'
    "    os.symlink(cachefile, outputfile)\n"
    "FileExistsError: [Errno 17] File exists: 'base.nc'"
)


def test_run_outcome_text_leads_with_the_plugins_paired_exception(
    app: FastAPI, db: Session, tmp_path
) -> None:
    """Snakemake's real record order, ERROR (class name only, traceback as
    message) then JOB_ERROR, through the plugin, the projection and the text."""

    def _record(event: str, msg: str, **extra: object) -> logging.LogRecord:
        record = logging.LogRecord("snakemake", logging.ERROR, "", 0, msg, (), None)
        record.event = event  # type: ignore[attr-defined]
        for key, value in extra.items():
            setattr(record, key, value)
        return record

    events_path = tmp_path / "events.jsonl"
    handler = LogHandler(
        common_settings=object(),  # type: ignore[arg-type]
        settings=LogHandlerSettings(events=str(events_path)),
    )
    handler.emit(_record("job_info", "", jobid=4, rule_name="base_network"))
    handler.emit(_record("error", _CACHE_TRACEBACK, exception="FileExistsError"))
    handler.emit(
        _record(
            "job_error",
            "Error in rule base_network:",
            jobid=4,
            rule_name="base_network",
        )
    )
    handler.close()

    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.FAILED, exit_code=1)
    storage.append_console(run.id, "WARNING: harmless pypsa warning\n")
    apply_events(db, run, parse_events(events_path.read_text()))
    db.commit()

    text = monitors_module.outcome_text(db, _fired_run_monitor(db, run, session))

    body = text.split("\n\n", 1)[1]
    assert body.startswith(
        "Failed jobs:\n- base_network (jobid 4): FileExistsError: [Errno 17] "
        "File exists: 'base.nc' @ /env/snakemake/caching/local.py:118"
    )
    assert "harmless pypsa warning" not in text
    assert "Recent logs:" not in text
    assert f"Call diagnose_run({run.id}) to find the cause and prepare a fix." in text
    assert text.endswith(
        f"Call get_run_status({run.id}) for each failed job's details."
    )
    assert _reload_run(db, run).error == (
        "FileExistsError: [Errno 17] File exists: 'base.nc'"
    )


def _reload_run(db: Session, run: Run) -> Run:
    db.expire_all()
    return db.get(Run, run.id)


def test_run_outcome_text_keeps_the_tail_when_no_job_has_an_exception(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.FAILED, exit_code=1)
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=2,
            rule="write_output",
            status=RunJobStatus.FAILED,
            error_message="Error in rule write_output:",
        )
    )
    db.commit()
    storage.append_console(run.id, "fixture workflow: failing on purpose\n")

    text = monitors_module.outcome_text(db, _fired_run_monitor(db, run, session))

    assert "- write_output (jobid 2): no exception captured" in text
    assert "Recent logs:" in text
    assert "failing on purpose" in text
    assert "diagnose_run" in text


def test_run_outcome_text_crashed_run_without_jobs_keeps_the_tail(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.CRASHED, exit_code=None)
    storage.append_console(
        run.id, "".join(f"line {n}\n" for n in range(50)) + "snakemake died\n"
    )

    text = monitors_module.outcome_text(db, _fired_run_monitor(db, run, session))

    assert "Failed jobs:" not in text
    assert "snakemake died" in text
    assert "line 20" not in text
    assert "line 21" in text


# --- early wake on the first failed job ------------------------------------


def _arm_run(db: Session, session: AgentSession, run: Run) -> AgentMonitor:
    return monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )


def _fail_job(db: Session, run: Run, job_id: int = 2) -> None:
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=job_id,
            rule="write_output",
            status=RunJobStatus.FAILED,
            error_message="Error in rule write_output:",
        )
    )
    db.commit()


def _siblings(db: Session, run: Run, original: AgentMonitor) -> list[AgentMonitor]:
    return list(
        db.scalars(
            select(AgentMonitor).where(
                AgentMonitor.subject_id == run.id, AgentMonitor.id != original.id
            )
        )
    )


async def test_first_failed_job_fires_one_early_sibling(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = _arm_run(db, session, run)

    await monitors_module.evaluate_monitors()
    assert _siblings(db, run, monitor) == []

    _fail_job(db, run)
    await monitors_module.evaluate_monitors()

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED
    assert monitor.early_fired_at is not None
    (sibling,) = _siblings(db, run, monitor)
    assert sibling.state == MonitorState.FIRED
    assert sibling.session_id == session.id
    assert sibling.message == "watching"
    assert sibling.settled_at is not None
    assert sibling.outcome == {
        "early_failure": True,
        "status": "RUNNING",
        "snakemake_job_id": 2,
    }

    _fail_job(db, run, job_id=3)
    await monitors_module.evaluate_monitors()
    assert len(_siblings(db, run, monitor)) == 1


async def test_terminal_status_still_fires_original_after_early_wake(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = _arm_run(db, session, run)
    _fail_job(db, run)
    await monitors_module.evaluate_monitors()

    run.status = RunStatus.FAILED
    run.exit_code = 1
    db.commit()
    await monitors_module.evaluate_monitors()

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["status"] == "FAILED"
    assert len(_siblings(db, run, monitor)) == 1


async def test_failure_and_terminal_in_one_tick_fire_only_the_terminal(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.FAILED, exit_code=1)
    monitor = _arm_run(db, session, run)
    _fail_job(db, run)

    await monitors_module.evaluate_monitors()

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.early_fired_at is None
    assert _siblings(db, run, monitor) == []


async def test_arm_by_subject_row_gets_the_early_wake(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = monitors_module.arm_by_subject(
        db,
        session=session,
        user=user,
        project=project,
        subject_id=run.id,
        timeout=None,
    )
    _fail_job(db, run)

    await monitors_module.evaluate_monitors()

    assert len(_siblings(db, run, monitor)) == 1


@pytest.mark.parametrize("dispatched", [True, False])
async def test_early_sibling_resume_turn_text(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch, *, dispatched: bool
) -> None:
    calls = _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    if dispatched:
        run.agent_session_id = session.id
    run.total_job_count = 10
    run.jobs_finished = 4
    db.commit()
    storage.append_console(run.id, "fixture workflow: failing on purpose\n")
    monitor = _arm_run(db, session, run)
    _fail_job(db, run)

    await monitors_module.evaluate_monitors()
    (delivery,) = monitors_module.claim_deliveries()
    (sibling,) = _siblings(db, run, monitor)
    assert delivery.monitor_ids == [sibling.id]
    await resume_module.start_resume_turn(delivery, app.state.turns)

    db.expire_all()
    event_msg = db.get(AgentSession, session.id).messages[0]
    text = next(p["text"] for p in event_msg.parts["parts"] if p["type"] == "text")
    assert (
        f"Run {run.id} ({run.workflow}): a job failed, the run is still RUNNING."
        in text
    )
    assert "- write_output (jobid 2)" in text
    assert "4 of 10 jobs finished." in text
    assert "Recent logs:" in text
    assert "failing on purpose" in text
    if dispatched:
        assert f"Call cancel_run({run.id}) to stop it" in text
        assert "the user can cancel it from the run page." not in text
    else:
        assert "cancel_run" not in text
        assert "the user can cancel it from the run page." in text
    assert text.endswith("You will be woken again when it ends.")
    assert len(calls) == 1


async def test_early_sibling_delivered_with_terminal_row_drops_cancel_lines(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    run.agent_session_id = session.id
    db.commit()
    monitor = _arm_run(db, session, run)
    _fail_job(db, run)
    await monitors_module.evaluate_monitors()

    run.status = RunStatus.FAILED
    run.exit_code = 1
    db.commit()
    await monitors_module.evaluate_monitors()

    (delivery,) = monitors_module.claim_deliveries()
    (sibling,) = _siblings(db, run, monitor)
    assert set(delivery.monitor_ids) == {sibling.id, monitor.id}
    await resume_module.start_resume_turn(delivery, app.state.turns)

    db.expire_all()
    event_msg = db.get(AgentSession, session.id).messages[0]
    text = next(p["text"] for p in event_msg.parts["parts"] if p["type"] == "text")
    assert "a job failed while the run was RUNNING" in text
    assert "has since ended with status FAILED" in text
    assert "the run is still" not in text
    assert "Call cancel_run" not in text
    assert "You will be woken again" not in text
    assert "finished with status FAILED" in text


async def test_early_sibling_of_a_cancelled_run_says_so(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    run.agent_session_id = session.id
    db.commit()
    monitor = _arm_run(db, session, run)
    _fail_job(db, run)
    await monitors_module.evaluate_monitors()

    run.status = RunStatus.CANCELLED
    db.commit()
    await monitors_module.evaluate_monitors()

    (sibling,) = _siblings(db, run, monitor)
    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED
    text = monitors_module._run_outcome_text(db, sibling)
    assert "since cancelled" in text
    assert "cancel_run" not in text
    assert "woken again" not in text
    assert "final result follows" not in text
    assert "Recent logs" not in text


async def test_early_sibling_listed_once_main_row_is_not_armed(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = _arm_run(db, session, run)
    _fail_job(db, run)
    await monitors_module.evaluate_monitors()
    (sibling,) = _siblings(db, run, monitor)

    monitor.state = MonitorState.CLEARED
    db.commit()

    listed = monitors_module.active_monitors(db, [session.id])[session.id]
    assert [m.id for m in listed] == [sibling.id]


async def test_pending_early_sibling_is_not_an_active_monitor(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = _arm_run(db, session, run)
    _fail_job(db, run)
    await monitors_module.evaluate_monitors()

    (sibling,) = _siblings(db, run, monitor)
    assert sibling.delivered_at is None
    listed = monitors_module.active_monitors(db, [session.id])[session.id]
    assert [m.id for m in listed] == [monitor.id]
    (delivery,) = monitors_module.claim_deliveries()
    assert delivery.monitor_ids == [sibling.id]


# --- task success text ----------------------------------------------------


def test_task_success_text_string_result_names_the_commit() -> None:
    monitor = _monitor(
        kind=MonitorKind.TASK,
        state=MonitorState.FIRED,
        outcome=None,
        name="workflow clone",
    )

    text = monitors_module._task_success_text(monitor, {"data": "abc1234"})

    assert (
        text
        == f"Task workflow clone ({monitor.subject_id}) finished at commit abc1234."
    )
    assert "finished. at" not in text


# --- heal_orphaned_streaming -----------------------------------------------


async def test_heal_orphaned_streaming_unblocks_a_deferred_delivery(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    orphan = add_message(db, session, status="streaming")
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )
    await monitors_module.evaluate_monitors()

    assert monitors_module.claim_deliveries() == []

    healed = status_module.heal_orphaned_streaming()

    assert healed == 1
    db.refresh(orphan)
    assert orphan.status == "interrupted"
    assert orphan.completed_at is not None
    deliveries = monitors_module.claim_deliveries()
    assert deliveries == [Delivery(session_id=session.id, monitor_ids=[monitor.id])]


# --- heal_half_claimed_monitors ---------------------------------------------


async def test_heal_half_claimed_monitors_releases_only_the_stranded(
    app: FastAPI, db: Session
) -> None:
    """A crash between the claim and the delivery's commit leaves a monitor
    claimed but undelivered. The heal makes it claimable again and leaves
    delivered and never-claimed monitors alone."""
    user = add_user(db)
    project = add_project(db, user)

    def fired(session: AgentSession) -> AgentMonitor:
        run = add_run(db, project=project, status=RunStatus.COMPLETED)
        return monitors_module.arm_monitor(
            db,
            session=session,
            kind=MonitorKind.RUN,
            subject_id=run.id,
            name=run.workflow,
            message="watching",
        )

    stranded_session = add_session(db, user, project)
    stranded = fired(stranded_session)
    delivered_session = add_session(db, user, project)
    delivered = fired(delivered_session)
    await monitors_module.evaluate_monitors()
    assert len(monitors_module.claim_deliveries()) == 2
    event = add_message(db, delivered_session, role="event", status="complete")
    db.refresh(delivered)
    delivered.delivered_message_id = event.id
    db.commit()
    unclaimed_session = add_session(db, user, project)
    unclaimed = fired(unclaimed_session)
    # Listed pending, yet nothing will ever claim it again.
    assert monitors_module.claim_deliveries() == []

    released = monitors_module.heal_half_claimed_monitors()

    assert released == 1
    db.refresh(delivered)
    assert delivered.delivered_at is not None
    assert delivered.delivered_message_id == event.id
    db.refresh(unclaimed)
    assert unclaimed.delivered_at is None
    pending = monitors_module.active_monitors(db, [stranded_session.id])
    assert [m.id for m in pending[stranded_session.id]] == [stranded.id]
    await monitors_module.evaluate_monitors()
    claimable = {
        d.session_id: d.monitor_ids for d in monitors_module.claim_deliveries()
    }
    assert claimable[stranded_session.id] == [stranded.id]
    assert delivered_session.id not in claimable
