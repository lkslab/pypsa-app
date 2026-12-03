"""The fired-run and clone outcome text, the bundle verdict wait, the early wake and
the deliveries evaluation enqueues."""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import func, select

from tests.backend.services.agent.monitors.helpers import _fired_run_monitor, _monitor

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


from pypsa_app.backend import jobs as jobs_module
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    Job,
    MonitorKind,
    MonitorState,
    Project,
    Run,
    RunJob,
    RunJobStatus,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent import outcomes as outcomes_module
from pypsa_app.backend.services.agent.monitors import clear_monitor
from pypsa_app.backend.services.agent.session_log import (
    MemorySessionLog,
)
from pypsa_app.backend.services.networks import scan as scan_module
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.record import apply_events
from pypsa_app.backend.workdir.paths import project_dir
from runner.events import parse_events
from runner.plugin.snakemake_logger_plugin_pypsa_app import (
    LogHandler,
    LogHandlerSettings,
)
from tests.support.agent import (
    evaluate_monitors,
    open_interactive,
)
from tests.support.agent_llm import seed_agent_models
from tests.support.agent_monitors import (
    add_run,
    add_session,
    add_study_run,
    arm_run,
    fail_job,
)
from tests.support.networks import add_network as _add_network
from tests.support.study import study_for
from tests.support.users import add_project, add_user, editor_access


def add_network(*, project: Project, run: Run, name: str) -> str:
    return _add_network(project, name=name, source_run_id=run.id)


def _make_ready(db: Session) -> None:
    """Store a usable model config, the precondition `open_interactive_turn` checks
    (through `agent_capability`) before it will open a turn at all."""
    runtime_settings.write(db, {"agent_llm_api_key": "sk-test"}, actor="test")
    seed_agent_models(db, "m1")


# --- fired run text ------------------------------------------------------


def test_run_outcome_text_includes_networks_bundle_and_log_tail(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(
        db,
        project=project,
        status=RunStatus.FAILED,
        exit_code=1,
        study_id=study_for(db, session).id,
        configfile="bundle.yaml",
    )
    net = add_network(project=project, run=run, name="base")
    storage.append_console(run.id, "line one\nboom: it failed\n")

    add_study_run(db, session, run, verdict="pass")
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

    text = outcomes_module.outcome_text(db, monitor)

    assert "Networks from this run:" in text
    assert f':network{{id="{net}"}} (base)' in text
    assert "Bundle verdict: pass" in text
    assert "boom: it failed" in text


def test_run_outcome_text_does_not_enqueue_or_commit_reconcile_work(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED, exit_code=0)
    add_network(project=project, run=run, name="base")
    # A source no verdict covers is due, which the listing used to enqueue.
    source = project_dir(project) / "networks" / "new.nc"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"x")
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.outcome = {"status": "COMPLETED", "exit_code": 0, "status_reason": None}
    db.commit()

    def boom(*args: object, **kwargs: object) -> bool:
        raise AssertionError("the claim's transaction must not enqueue or commit")

    monkeypatch.setattr(scan_module, "enqueue_reconcile", boom)

    text = outcomes_module.outcome_text(db, monitor)

    assert "Networks from this run:" in text


@pytest.mark.parametrize(
    ("verdict", "pointer"),
    [
        ("transient", "absent"),
        ("infra-error", "absent"),
        ("fail", "present"),
        ("pass", "present"),
    ],
)
def test_run_outcome_text_points_at_the_diagnostician_by_bundle_verdict(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    verdict: str,
    pointer: str,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(
        db,
        project=project,
        status=RunStatus.FAILED,
        exit_code=1,
        study_id=study_for(db, session).id,
        configfile="bundle.yaml",
    )
    add_study_run(db, session, run, verdict=verdict)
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

    text = outcomes_module.outcome_text(db, monitor)

    assert ('delegate(agent="diagnostician"' in text) == (pointer == "present")
    assert f"get_run_status({run.id})" in text


def test_run_outcome_text_log_tail_degrades_without_a_log_file(db: Session) -> None:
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

    text = outcomes_module.outcome_text(db, monitor)

    assert "logs unavailable" in text


_CACHE_TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "/env/snakemake/caching/local.py", line 118, in fetch\n'
    "    os.symlink(cachefile, outputfile)\n"
    "FileExistsError: [Errno 17] File exists: 'base.nc'"
)


def test_run_outcome_text_leads_with_the_plugins_paired_exception(
    db: Session, tmp_path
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

    text = outcomes_module.outcome_text(db, _fired_run_monitor(db, run, session))

    body = text.split("\n\n", 1)[1]
    assert body.startswith(
        "Failed jobs:\n- base_network (jobid 4): FileExistsError: [Errno 17] "
        "File exists: 'base.nc' @ /env/snakemake/caching/local.py:118"
    )
    assert "harmless pypsa warning" not in text
    assert "Recent logs:" not in text
    assert (
        f'Call delegate(agent="diagnostician", brief="Diagnose failed run {run.id}.") '
        "to find the cause and prepare a fix."
    ) in text
    assert text.endswith(
        f"Call get_run_status({run.id}) for each failed job's details."
    )
    assert _reload_run(db, run).error == (
        "FileExistsError: [Errno 17] File exists: 'base.nc'"
    )


def _reload_run(db: Session, run: Run) -> Run:
    db.expire_all()
    return db.get(Run, run.id)


def test_run_outcome_text_keeps_the_tail_when_an_enriched_job_has_no_cause(
    db: Session,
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
            traceback="== tail of logs/w.log (last 4096 bytes) ==\nnothing useful",
        )
    )
    db.commit()
    storage.append_console(run.id, "fixture workflow: failing on purpose\n")

    text = outcomes_module.outcome_text(db, _fired_run_monitor(db, run, session))

    assert "- write_output (jobid 2): no exception captured" in text
    assert "Recent logs:" in text


def test_run_outcome_text_keeps_the_tail_when_no_job_has_an_exception(
    db: Session,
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

    text = outcomes_module.outcome_text(db, _fired_run_monitor(db, run, session))

    assert "- write_output (jobid 2): no exception captured" in text
    assert "Recent logs:" in text
    assert "failing on purpose" in text
    assert "get_run_status" in text


def test_run_outcome_text_crashed_run_without_jobs_keeps_the_tail(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.CRASHED, exit_code=None)
    storage.append_console(
        run.id, "".join(f"line {n}\n" for n in range(50)) + "snakemake died\n"
    )

    text = outcomes_module.outcome_text(db, _fired_run_monitor(db, run, session))

    assert "Failed jobs:" not in text
    assert "snakemake died" in text
    assert "line 20" not in text
    assert "line 21" in text


# --- bundle runs wait for their verdict row ------------------------------------


async def test_a_bundle_run_without_a_verdict_row_stays_armed_until_it_exists(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(
        db,
        project=project,
        status=RunStatus.COMPLETED,
        study_id=study_for(db, session).id,
    )
    monitor = arm_run(db, session, run)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED
    assert jobs_module.open_job(db, "delivery", session.id) is None

    row = add_study_run(db, session, run)
    await evaluate_monitors(MemorySessionLog())
    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED

    row.verdict = "pass"
    db.commit()
    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["status"] == "COMPLETED"


async def test_a_plain_run_fires_on_status_alone(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    monitor = arm_run(db, session, run)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED


async def test_a_bundle_run_awaiting_its_verdict_does_not_expire_at_the_deadline(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(
        db,
        project=project,
        status=RunStatus.FAILED,
        study_id=study_for(db, session).id,
    )
    monitor = arm_run(db, session, run)
    monitor.deadline = utcnow() - timedelta(seconds=1)
    db.commit()

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED


async def test_a_study_run_row_without_a_verdict_stays_armed_past_the_deadline(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(
        db,
        project=project,
        status=RunStatus.FAILED,
        study_id=study_for(db, session).id,
    )
    add_study_run(db, session, run, verdict=None)
    monitor = arm_run(db, session, run)
    monitor.deadline = utcnow() - timedelta(seconds=1)
    db.commit()

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED
    assert monitor.outcome is None


# --- early wake on the first failed job ------------------------------------


def _monitor_rows(db: Session, run: Run) -> list[AgentMonitor]:
    return list(
        db.scalars(select(AgentMonitor).where(AgentMonitor.subject_id == run.id))
    )


async def test_first_failed_job_stamps_early_fired_at_on_the_one_row(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = arm_run(db, session, run)

    await evaluate_monitors(MemorySessionLog())
    db.refresh(monitor)
    assert monitor.early_fired_at is None

    fail_job(db, run)
    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED
    assert monitor.outcome is None
    stamped = monitor.early_fired_at
    assert stamped is not None
    assert monitor.early_delivered_message_id is None
    assert _monitor_rows(db, run) == [monitor]


async def test_a_second_tick_stamps_nothing_more(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = arm_run(db, session, run)
    fail_job(db, run)
    await evaluate_monitors(MemorySessionLog())
    db.refresh(monitor)
    first = monitor.early_fired_at

    fail_job(db, run, job_id=3)
    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.early_fired_at == first
    assert _monitor_rows(db, run) == [monitor]
    assert db.scalar(select(func.count()).select_from(Job)) == 1


async def test_a_failed_job_past_the_deadline_stamps_and_expires_in_one_tick(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = arm_run(db, session, run)
    monitor.deadline = utcnow() - timedelta(seconds=1)
    db.commit()
    fail_job(db, run)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.EXPIRED
    assert monitor.outcome == {"expired": True, "status": "RUNNING"}
    assert monitor.early_fired_at is not None
    assert monitor.settled_at is not None


async def test_the_terminal_status_fires_the_row_after_the_early_wake(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = arm_run(db, session, run)
    fail_job(db, run)
    await evaluate_monitors(MemorySessionLog())

    run.status = RunStatus.FAILED
    run.exit_code = 1
    db.commit()
    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["status"] == "FAILED"
    assert monitor.early_fired_at is not None
    assert _monitor_rows(db, run) == [monitor]


async def test_a_terminal_in_the_same_tick_fires_the_row_with_no_early_stamp(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.FAILED, exit_code=1)
    monitor = arm_run(db, session, run)
    fail_job(db, run)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.early_fired_at is None


async def test_arm_by_subject_row_gets_the_early_wake(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = monitors_module.arm_by_subject(
        db,
        access=editor_access(project, user),
        session=session,
        subject_id=run.id,
        timeout=None,
    )
    fail_job(db, run)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.early_fired_at is not None


# --- evaluate enqueues the deliveries -----------------------------------------


async def test_evaluate_enqueues_one_delivery_per_session_with_a_pending_wake(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    waking = add_session(db, user, project)
    other = add_session(db, user, project)
    quiet = add_session(db, user, project)
    for session in (waking, waking, other):
        arm_run(db, session, add_run(db, project=project, status=RunStatus.COMPLETED))
    arm_run(db, quiet, add_run(db, project=project, status=RunStatus.RUNNING))

    await evaluate_monitors(MemorySessionLog())
    await evaluate_monitors(MemorySessionLog())

    queued = db.scalars(select(Job).where(Job.kind == "delivery")).all()
    assert sorted(job.ref_id for job in queued) == sorted([waking.id, other.id])
    assert {job.group_key for job in queued} == {
        f"session:{waking.id}",
        f"session:{other.id}",
    }


async def test_evaluate_enqueues_nothing_for_a_session_with_an_open_delivery(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    arm_run(db, session, add_run(db, project=project, status=RunStatus.COMPLETED))
    jobs_module.enqueue(db, "delivery", session.id, group_key=f"session:{session.id}")
    db.commit()

    await evaluate_monitors(MemorySessionLog())

    assert db.scalar(select(func.count()).select_from(Job)) == 1


async def test_an_early_wake_enqueues_a_delivery(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    arm_run(db, session, run)
    fail_job(db, run)

    await evaluate_monitors(MemorySessionLog())

    assert jobs_module.open_job(db, "delivery", session.id) is not None


async def test_a_cleared_row_alone_enqueues_no_delivery(db: Session) -> None:
    """A cleared note rides the next turn's fold, it never wakes the session."""
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    arm_run(db, session, add_run(db, project=project, status=RunStatus.CANCELLED))

    await evaluate_monitors(MemorySessionLog())

    assert db.scalar(select(func.count()).select_from(Job)) == 0


# --- clone outcome text ---------------------------------------------------


def _clone_text(
    state: MonitorState, outcome: dict[str, Any]
) -> tuple[AgentMonitor, str]:
    monitor = _monitor(
        kind=MonitorKind.CLONE, state=state, outcome=outcome, name="workflow clone"
    )
    return monitor, outcomes_module._clone_outcome_text(monitor)


def test_clone_outcome_text_renders_the_four_sentences() -> None:
    monitor, text = _clone_text(
        MonitorState.FIRED, {"state": "ready", "sha": "abc1234"}
    )
    pid = monitor.subject_id
    assert text == f"Workflow clone of project {pid} finished at commit abc1234."

    _, text = _clone_text(MonitorState.FIRED, {"state": "failed", "error": "boom"})
    assert text.endswith("failed: boom")

    monitor, text = _clone_text(
        MonitorState.EXPIRED, {"expired": True, "state": "cloning"}
    )
    pid = monitor.subject_id
    assert text == (
        f"Monitor {monitor.id} on the workflow clone of project {pid} timed out; "
        f"it is still cloning. Call monitor({pid}) to keep waiting."
    )

    monitor, text = _clone_text(MonitorState.CLEARED, {"state": "absent"})
    pid = monitor.subject_id
    assert text == (
        f"Monitor {monitor.id} on the workflow clone of project {pid} cleared: absent."
    )


def test_open_interactive_turn_queues_the_reply_and_its_job(db: Session) -> None:
    _make_ready(db)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)

    spec = open_interactive(db, session, "hi")

    row = db.get(AgentMessage, spec.message_id)
    assert row is not None
    assert row.status == "queued"
    assert jobs_module.open_job(db, "turn", spec.message_id) is not None


def test_clear_monitor_settles_to_cleared_with_json_safe_outcome() -> None:
    monitor = AgentMonitor()
    now = utcnow()

    clear_monitor(monitor, {"id": uuid.uuid4()}, now)

    assert monitor.state == MonitorState.CLEARED
    assert isinstance(monitor.outcome["id"], str)
    assert monitor.settled_at == now
