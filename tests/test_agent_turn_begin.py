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
from pypsa_app.backend.services.agent import llm
from pypsa_app.backend.services.agent.turn_begin import TurnRefused, begin_turn
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.networks.verdicts import read_verdicts
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.workdir import project_dir
from tests.helpers.agent import seed_turn
from tests.helpers.agent_llm import seed_agent_models, stub_models_fetch
from tests.helpers.users import add_member, add_project, add_user


@pytest.fixture(autouse=True)
def _isolate_discovery():
    llm._discovery_cache.clear()
    yield
    llm._discovery_cache.clear()


def _ready(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    stub_models_fetch(monkeypatch, {"data": [{"id": "m1"}]})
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
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready(engine_db, monkeypatch)
    message = _queued(engine_db)

    turn = begin_turn(message.id)

    assert isinstance(turn, TurnInput)
    assert turn.message_id == message.id
    assert turn.prompt == "hi"
    assert turn.roles["chat"].model == "m1"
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
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready(engine_db, monkeypatch)
    user = add_user(engine_db, status=UserStatus.DISABLED)
    message = _queued(engine_db, user=user)

    refused = begin_turn(message.id)

    assert refused == TurnRefused("Your account is disabled")
    assert _row(engine_db, message).status == MessageStatus.ERROR
    assert _job_done(engine_db, message)


def test_a_viewer_is_refused(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready(engine_db, monkeypatch)
    project: Project = add_project(engine_db, add_user(engine_db))
    viewer: User = add_user(engine_db)
    add_member(engine_db, project, viewer, ProjectRole.VIEWER)
    message = _queued(engine_db, user=viewer, project=project)

    refused = begin_turn(message.id)

    assert refused == TurnRefused("You need the editor role on this project.")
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


def test_a_turn_over_an_unjudged_non_network_file_begins_and_records_the_verdict(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The scan's verdict write must not wait on the claim's write lock."""
    if engine_db.get_bind().dialect.name == "sqlite":
        # A deadlock fails in half a second, not after the 30 s default.
        event.listen(
            get_engine(),
            "connect",
            lambda conn, _: conn.execute("PRAGMA busy_timeout = 500"),
        )
        get_engine().dispose()
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    _ready(engine_db, monkeypatch)
    message = _queued(engine_db)
    project = message.session.project
    workdir = project_dir(project)
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "notes.nc").write_bytes(b"not a network")

    turn = begin_turn(message.id)

    assert isinstance(turn, TurnInput)
    verdicts = read_verdicts(engine_db, project)
    assert verdicts["notes.nc"].kind == "not_network"
