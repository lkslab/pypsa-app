"""`begin_turn`: the worker's claim of a queued turn, and every refusal it settles."""

from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from pypsa_app.backend import jobs
from pypsa_app.backend.database import get_engine
from pypsa_app.backend.models import (
    AgentMessage,
    Job,
    MessageStatus,
    Project,
    ProjectRole,
    User,
    UserStatus,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent.turn_begin import TurnRefused, begin_turn
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.networks.verdicts import read_verdicts
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.agent import seed_turn
from tests.support.agent_llm import seed_agent_models
from tests.support.jobs import drain_jobs
from tests.support.settings import settings_override
from tests.support.users import add_member, add_project, add_user


def _ready(db: Session) -> None:
    runtime_settings.write(db, {"agent_llm_api_key": "sk-test"}, actor="test")
    seed_agent_models(db, "m1")


def _queued(db: Session, **kwargs: object) -> AgentMessage:
    """A queued turn with its open job row, the shape the api leaves behind."""
    message = seed_turn(db, **kwargs)  # type: ignore[arg-type]
    jobs.enqueue(db, "turn", message.id, group_key=f"session:{message.session_id}")
    db.commit()
    return message


def _row(db: Session, message: AgentMessage) -> AgentMessage:
    db.expire_all()
    row = db.get(AgentMessage, message.id)
    assert row is not None
    return row


def _job_done(db: Session, message: AgentMessage) -> bool:
    db.expire_all()
    job = db.query(Job).filter_by(kind="turn", ref_id=message.id).one()
    return job.done_at is not None


def test_a_queued_turn_returns_its_input_and_reads_streaming(
    engine_db: Session,
) -> None:
    _ready(engine_db)
    message = _queued(engine_db)

    turn = begin_turn(message.id)

    assert isinstance(turn, TurnInput)
    assert turn.message_id == message.id
    assert turn.prompt == "hi"
    assert turn.model.model == "m1"
    row = _row(engine_db, message)
    assert row.status == MessageStatus.STREAMING
    assert not _job_done(engine_db, message)


def test_a_streaming_turn_is_interrupted_with_its_parts_kept(
    engine_db: Session,
) -> None:
    message = _queued(engine_db)
    message.status = MessageStatus.STREAMING
    message.parts = {"version": 1, "parts": [{"type": "text", "text": "half"}]}
    engine_db.commit()

    assert begin_turn(message.id) is None

    row = _row(engine_db, message)
    assert row.status == MessageStatus.INTERRUPTED
    assert row.parts["parts"] == [{"type": "text", "text": "half"}]
    assert row.completed_at is not None
    assert _job_done(engine_db, message)


@pytest.mark.parametrize(
    "status", [MessageStatus.COMPLETE, MessageStatus.CANCELLED, MessageStatus.ERROR]
)
def test_a_settled_turn_marks_its_job_done_and_runs_nothing(
    engine_db: Session, status: MessageStatus
) -> None:
    message = _queued(engine_db)
    message.status = status
    engine_db.commit()

    assert begin_turn(message.id) is None

    assert _row(engine_db, message).status == status
    assert _job_done(engine_db, message)


def test_a_deleted_turn_marks_its_job_done(engine_db: Session) -> None:
    message = _queued(engine_db)
    job_ref = message.id
    engine_db.delete(message)
    engine_db.commit()

    assert begin_turn(job_ref) is None

    engine_db.expire_all()
    assert engine_db.query(Job).filter_by(ref_id=job_ref).one().done_at is not None


def test_a_disabled_user_is_refused_and_the_turn_settles_in_error(
    engine_db: Session,
) -> None:
    _ready(engine_db)
    user = add_user(engine_db, status=UserStatus.DISABLED)
    message = _queued(engine_db, user=user)

    refused = begin_turn(message.id)

    assert refused == TurnRefused("Your account is disabled", message.session_id)
    row = _row(engine_db, message)
    assert row.status == MessageStatus.ERROR
    assert row.failure is not None
    assert row.failure["kind"] == "refused"
    assert row.failure["message"] == "Your account is disabled"
    assert _job_done(engine_db, message)


def test_a_viewer_is_refused(engine_db: Session) -> None:
    _ready(engine_db)
    project: Project = add_project(engine_db, add_user(engine_db))
    viewer: User = add_user(engine_db)
    add_member(engine_db, project, viewer, ProjectRole.VIEWER)
    message = _queued(engine_db, user=viewer, project=project)

    refused = begin_turn(message.id)

    assert refused == TurnRefused(
        "You need the editor role on this project.", message.session_id
    )
    assert _row(engine_db, message).status == MessageStatus.ERROR
    assert _job_done(engine_db, message)


def test_an_input_that_cannot_be_built_is_refused(engine_db: Session) -> None:
    message = _queued(engine_db)  # no assistant model is configured

    refused = begin_turn(message.id)

    assert isinstance(refused, TurnRefused)
    assert "No assistant model" in refused.detail
    row = _row(engine_db, message)
    assert row.status == MessageStatus.ERROR
    assert _job_done(engine_db, message)


def test_a_turn_over_an_unjudged_non_network_file_begins_and_queues_the_verdict(
    engine_db: Session, tmp_path: Path
) -> None:
    """The listing's reconcile enqueue must not wait on the claim's write lock."""
    if engine_db.get_bind().dialect.name == "sqlite":
        # A deadlock fails in half a second, not after the 30 s default.
        event.listen(
            get_engine(),
            "connect",
            lambda conn, _: conn.execute("PRAGMA busy_timeout = 500"),
        )
        get_engine().dispose()
    settings_override(mode="server", data_dir=str(tmp_path))
    _ready(engine_db)
    message = _queued(engine_db)
    project = message.session.project
    workdir = project_dir(project)
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "notes.nc").write_bytes(b"not a network")

    turn = begin_turn(message.id)

    assert isinstance(turn, TurnInput)
    assert jobs.open_job(engine_db, "reconcile", project.id) is not None
    assert drain_jobs(kinds=("reconcile",)) == 1
    verdicts = read_verdicts(engine_db, project)
    assert verdicts["notes.nc"].kind == "not_network"


def test_a_hard_wallet_at_zero_settles_the_turn_with_a_budget_failure(
    engine_db: Session,
) -> None:
    _ready(engine_db)
    settings_override(mode="server", billing_enabled=True)
    message = _queued(engine_db)

    refused = begin_turn(message.id)

    assert isinstance(refused, TurnRefused)
    assert "balance" in refused.detail
    row = _row(engine_db, message)
    assert row.status == MessageStatus.ERROR
    assert row.failure is not None
    assert row.failure["kind"] == "budget"
    assert row.failure["message"] == refused.detail
    assert _job_done(engine_db, message)
