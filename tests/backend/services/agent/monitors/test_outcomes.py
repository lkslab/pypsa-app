"""The verdict block of a fired monitor: outcomes, a missing row, task failure."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from tests.backend.services.agent.monitors.helpers import _fired_run_monitor

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


from pypsa_app.backend.models import (
    AgentMonitor,
    Run,
    RunJobCauseClass,
    RunStatus,
    StudyRun,
)
from pypsa_app.backend.services.agent import outcomes as outcomes_module
from tests.support.agent_monitors import (
    add_run,
    add_session,
    add_study_run,
)
from tests.support.study import study_for
from tests.support.users import add_project, add_user

# --- outcomes, verdict block, no row, task failure, early wake ----------------


def _fired_bundle_monitor(
    db: Session, *, verdict: str | None, cause: RunJobCauseClass | None = None
) -> AgentMonitor:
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
    if verdict is not None:
        add_study_run(db, session, run, verdict=verdict, cause=cause)
    return _fired_run_monitor(db, run, session)


def test_a_fired_bundle_monitor_with_no_row_says_no_settlement_recorded(
    db: Session,
) -> None:
    monitor = _fired_bundle_monitor(db, verdict=None)

    text = outcomes_module.outcome_text(db, monitor)

    assert "Bundle verdict: infra-error" in text
    assert "Cause: no settlement recorded" in text
    assert 'delegate(agent="diagnostician"' in text


def test_verdict_block_renders_the_cause_then_the_fail_lines() -> None:
    row = StudyRun(
        run_id=uuid.uuid4(),
        verdict="fail",
        cause=RunJobCauseClass.SOLVER,
        findings=[{"level": "fail", "code": "network-missing", "msg": "a.nc"}],
    )

    text = outcomes_module.verdict_block(row)

    assert text.splitlines() == [
        "Bundle verdict: fail",
        "Cause: solver",
        "[FAIL] network-missing: a.nc",
        "-- study-settlement: 0 pass, 0 warn, 1 fail, 0 skip",
    ]


def test_verdict_block_of_a_transient_shows_the_job_cause_text() -> None:
    row = StudyRun(
        run_id=uuid.uuid4(),
        verdict="transient",
        cause=RunJobCauseClass.EXTERNAL_TRANSIENT,
        findings=[
            {
                "level": "warn",
                "code": "external-transient",
                "msg": "HTTP 503 from the data host",
            }
        ],
    )

    text = outcomes_module.verdict_block(row)

    assert text.splitlines() == [
        "Bundle verdict: transient",
        "Cause: HTTP 503 from the data host",
        "[WARN] external-transient: HTTP 503 from the data host",
        "-- study-settlement: 0 pass, 1 warn, 0 fail, 0 skip",
    ]


def test_verdict_block_of_a_cancelled_run_shows_its_reason() -> None:
    row = StudyRun(
        run_id=uuid.uuid4(),
        verdict="infra-error",
        findings=[
            {"level": "warn", "code": "run-cancelled", "msg": "cancelled by user"}
        ],
    )

    text = outcomes_module.verdict_block(row)

    assert text.splitlines() == [
        "Bundle verdict: infra-error",
        "[WARN] run-cancelled: cancelled by user",
        "-- study-settlement: 0 pass, 1 warn, 0 fail, 0 skip",
    ]


def test_verdict_block_of_a_pass_has_no_manifest_line_or_findings() -> None:
    row = StudyRun(run_id=uuid.uuid4(), verdict="pass", findings=[])

    assert outcomes_module.verdict_block(row) == "Bundle verdict: pass"


def test_verdict_block_without_a_row_is_an_infra_error() -> None:
    assert outcomes_module.verdict_block(None).splitlines() == [
        "Bundle verdict: infra-error",
        "Cause: no settlement recorded",
    ]


def test_clone_failure_keys_off_the_failed_state() -> None:
    assert outcomes_module.clone_failure({"state": "failed", "error": "x"}) == (
        True,
        "x",
    )
    assert outcomes_module.clone_failure(
        {"state": "succeeded", "result": {"status": "error", "error": "n"}}
    ) == (False, None)
    assert outcomes_module.clone_failure({"state": "FAILURE"}) == (False, None)


def _passed_monitor(db: Session, records: list[dict[str, object]]) -> AgentMonitor:
    monitor = _fired_bundle_monitor(db, verdict="pass")
    run = db.get(Run, monitor.subject_id)
    run.status = RunStatus.COMPLETED
    monitor.outcome = {"status": "COMPLETED", "exit_code": 0, "records": records}
    db.commit()
    return monitor


def test_a_ready_solved_record_ends_the_wake_with_the_close_pointer(
    db: Session,
) -> None:
    monitor = _passed_monitor(
        db,
        [{"path": "a.nc", "stage": "solved", "state": "ready", "error": None}],
    )

    text = outcomes_module.outcome_text(db, monitor)

    assert "Verify records:\n- a.nc (solved): ready" in text
    assert text.endswith(f"Call close_study({monitor.subject_id})")


def test_a_failed_or_converting_solved_record_says_the_result_cannot_close(
    db: Session,
) -> None:
    monitor = _passed_monitor(
        db,
        [
            {"path": "a.nc", "stage": "solved", "state": "failed", "error": "bad nc"},
            {
                "path": "b.nc",
                "stage": "collected",
                "state": "converting",
                "error": None,
            },
        ],
    )

    text = outcomes_module.outcome_text(db, monitor)

    assert "- a.nc (solved): failed: bad nc" in text
    assert "- b.nc (collected): converting" in text
    assert "Call close_study" not in text
    assert "cannot close" in text
    assert "conversion failed" in text
