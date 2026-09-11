"""Event-driven resume of agent sessions when a linked run reaches terminal.

find_pending_resumes claims terminal linked runs once; start_resume_turn injects
the result payload as a fresh user turn. TurnRegistry.start is faked so no real
turn runs.
"""

import asyncio
import uuid

import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Network,
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    UserRole,
)
from pypsa_app.backend.services.agent import history as build_history_module
from pypsa_app.backend.services.agent import resume as resume_module
from snakedispatch.models import TailResponse

pytestmark = pytest.mark.prefect


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


def add_user(db: Session) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=UserRole.USER)
    db.add(user)
    db.commit()
    return user


def add_backend(db: Session) -> SnakedispatchBackend:
    name = f"b-{uuid.uuid4().hex[:6]}"
    backend = SnakedispatchBackend(name=name, url=f"http://{name}.invalid")
    db.add(backend)
    db.commit()
    return backend


def add_project(db: Session, owner: User) -> Project:
    project = Project(user_id=owner.id, name="p")
    db.add(project)
    db.commit()
    return project


def add_session(db: Session, user: User) -> AgentSession:
    session = AgentSession(user_id=user.id)
    db.add(session)
    db.commit()
    return session


def add_run(
    db: Session,
    *,
    user: User,
    status: RunStatus = RunStatus.COMPLETED,
    session_id: uuid.UUID | None = None,
    backend_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
    exit_code: int | None = 0,
    kind: str = "study",
    configfile: str | None = None,
) -> Run:
    run_id = uuid.uuid4()
    run = Run(
        id=run_id,
        # A non-None git_sha is the launcher's own "a job exists" signal
        # (``_log_tail`` reads it the same way ``run_queries`` does), standing
        # in for the old ``snakedispatch_job_id is not None`` check.
        git_sha=("a" * 40) if backend_id else None,
        user_id=user.id,
        backend_id=backend_id,
        project_id=project_id,
        workflow="pypsa-eur",
        status=status,
        exit_code=exit_code,
        agent_session_id=session_id,
        kind=kind,
        configfile=configfile,
    )
    db.add(run)
    db.commit()
    return run


def add_message(
    db: Session, session: AgentSession, *, role: str = "assistant", status: str
) -> AgentMessage:
    message = AgentMessage(session_id=session.id, role=role, parts={}, status=status)
    db.add(message)
    db.commit()
    return message


def add_network(db: Session, *, user: User, run: Run, name: str) -> Network:
    network = Network(
        user_id=user.id,
        source_run_id=run.id,
        name=name,
        filename=f"{name}.nc",
        record_path=f"/tmp/{uuid.uuid4().hex}",
    )
    db.add(network)
    db.commit()
    return network


# --- find_pending_resumes -------------------------------------------------


def test_terminal_linked_run_resumes_exactly_once(app: FastAPI, db: Session) -> None:
    user = add_user(db)
    session = add_session(db, user)
    run = add_run(db, user=user, status=RunStatus.COMPLETED, session_id=session.id)

    first = resume_module.find_pending_resumes()
    second = resume_module.find_pending_resumes()

    assert first == [run.id]
    assert second == []


def test_non_terminal_and_unlinked_runs_are_skipped(app: FastAPI, db: Session) -> None:
    user = add_user(db)
    session = add_session(db, user)
    add_run(db, user=user, status=RunStatus.RUNNING, session_id=session.id)
    add_run(db, user=user, status=RunStatus.COMPLETED, session_id=None)

    assert resume_module.find_pending_resumes() == []


def test_cancelled_linked_run_is_not_resumed(app: FastAPI, db: Session) -> None:
    user = add_user(db)
    session = add_session(db, user)
    add_run(db, user=user, status=RunStatus.CANCELLED, session_id=session.id)

    assert resume_module.find_pending_resumes() == []


def test_streaming_session_defers_resume_until_settled(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    session = add_session(db, user)
    message = add_message(db, session, status="streaming")
    run = add_run(db, user=user, status=RunStatus.COMPLETED, session_id=session.id)

    assert resume_module.find_pending_resumes() == []

    message.status = "complete"
    db.commit()

    assert resume_module.find_pending_resumes() == [run.id]
    assert resume_module.find_pending_resumes() == []


# --- heal_orphaned_streaming ----------------------------------------------


def test_heal_orphaned_streaming_settles_rows_and_unblocks_resume(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    session = add_session(db, user)
    orphan = add_message(db, session, status="streaming")
    run = add_run(db, user=user, status=RunStatus.COMPLETED, session_id=session.id)

    # The orphaned row blocks the resume until it is healed.
    assert resume_module.find_pending_resumes() == []

    healed = resume_module.heal_orphaned_streaming()

    assert healed == 1
    db.refresh(orphan)
    assert orphan.status == "interrupted"
    assert resume_module.find_pending_resumes() == [run.id]


def test_heal_orphaned_streaming_leaves_settled_rows_untouched(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    session = add_session(db, user)
    complete = add_message(db, session, status="complete")
    errored = add_message(db, session, role="assistant", status="error")

    assert resume_module.heal_orphaned_streaming() == 0

    db.refresh(complete)
    db.refresh(errored)
    assert complete.status == "complete"
    assert errored.status == "error"


# --- start_resume_turn ----------------------------------------------------


def _capture_start_turn(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    calls: list[dict] = []
    monkeypatch.setattr(app.state.turns, "start", lambda **kw: calls.append(kw))
    return calls


def test_resume_completed_run_injects_user_and_assistant(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    session = add_session(db, user)
    run = add_run(db, user=user, status=RunStatus.COMPLETED, session_id=session.id)
    net = add_network(db, user=user, run=run, name="base")

    asyncio.run(
        resume_module.start_resume_turn(
            run.id, app.state.backend_registry, app.state.turns
        )
    )

    with_msgs = db.get(AgentSession, session.id)
    db.refresh(with_msgs)
    roles = [m.role for m in with_msgs.messages]
    assert roles == ["event", "assistant"]
    event_msg, assistant_msg = with_msgs.messages
    parts = event_msg.parts["parts"]
    assert [p["type"] for p in parts] == ["text", "run-ref"]
    text = parts[0]["text"]
    assert "COMPLETED" in text
    assert net.name in text
    assert str(net.id) in text
    assert parts[1]["run_id"] == str(run.id)
    assert parts[1]["name"] == (run.configfile or run.workflow)
    assert assistant_msg.status == "streaming"
    assert len(calls) == 1
    assert calls[0]["session_id"] == session.id
    assert calls[0]["message_id"] == assistant_msg.id


def test_resume_passes_session_instructions_to_start_turn(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    session = add_session(db, user)
    session.instructions = "Answer in French."
    db.commit()
    run = add_run(db, user=user, status=RunStatus.COMPLETED, session_id=session.id)

    asyncio.run(
        resume_module.start_resume_turn(
            run.id, app.state.backend_registry, app.state.turns
        )
    )

    assert calls[0]["instructions"] == "Answer in French."


def test_event_message_reaches_model_as_a_user_turn(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The event row is the fresh prompt, so it rides `prompt`, not `history`."""
    calls = _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    session = add_session(db, user)
    run = add_run(db, user=user, status=RunStatus.COMPLETED, session_id=session.id)

    asyncio.run(
        resume_module.start_resume_turn(
            run.id, app.state.backend_registry, app.state.turns
        )
    )

    assert "COMPLETED" in calls[0]["prompt"]
    assert calls[0]["history"] == []


def test_resume_passes_prompt_and_history_built_by_build_history(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The kwargs handed to start_turn are exactly what build_history/prompt produce."""
    calls = _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    session = add_session(db, user)
    add_message(db, session, role="user", status="complete")
    db.refresh(session)
    session.messages[0].parts = {
        "version": 1,
        "parts": [{"type": "text", "text": "earlier question"}],
    }
    db.commit()
    add_message(db, session, role="assistant", status="complete")
    db.refresh(session)
    session.messages[1].parts = {
        "version": 1,
        "parts": [{"type": "text", "text": "earlier answer"}],
    }
    db.commit()
    db.refresh(session)
    run = add_run(db, user=user, status=RunStatus.COMPLETED, session_id=session.id)

    asyncio.run(
        resume_module.start_resume_turn(
            run.id, app.state.backend_registry, app.state.turns
        )
    )

    db.refresh(session)
    expected_history = build_history_module.build_history(session)
    assert calls[0]["history"] == expected_history
    assert calls[0]["history"] == [
        {"kind": "text", "role": "user", "content": "earlier question"},
        {"kind": "text", "role": "assistant", "content": "earlier answer"},
    ]
    assert "COMPLETED" in calls[0]["prompt"]


def test_resume_failed_run_includes_log_tail(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    backend = add_backend(db)
    project = add_project(db, user)
    session = add_session(db, user)
    run = add_run(
        db,
        user=user,
        status=RunStatus.FAILED,
        session_id=session.id,
        backend_id=backend.id,
        project_id=project.id,
        exit_code=1,
    )

    class _Client:
        def tail(
            self, job_id: str, workdir: str, stream: str, offset: int
        ) -> TailResponse:
            assert stream == "console"
            if offset == 0:
                return TailResponse(
                    stream="console",
                    offset=0,
                    next_offset=24,
                    data="line one\nboom: it failed\n",
                    exited=False,
                )
            return TailResponse(
                stream="console",
                offset=offset,
                next_offset=offset,
                data="",
                exited=False,
            )

    monkeypatch.setattr(
        app.state.backend_registry, "get_backend", lambda _bid: _Client()
    )

    asyncio.run(
        resume_module.start_resume_turn(
            run.id, app.state.backend_registry, app.state.turns
        )
    )

    session = db.get(AgentSession, session.id)
    db.refresh(session)
    text = session.messages[0].parts["parts"][0]["text"]
    assert "Recent logs:" in text
    assert "boom: it failed" in text
    assert len(calls) == 1


def test_resume_failed_run_log_tail_does_not_follow_a_still_running_job(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A CRASHED/FAILED row can be a *forced* terminal the reconcile poller
    wrote while the remote launcher job is still alive (a lost heartbeat,
    RUN_MAX_DURATION). The log tail must consume what is there and stop,
    never polling a job that never reports ``exited``, or this resume turn
    hangs forever."""
    _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    backend = add_backend(db)
    project = add_project(db, user)
    session = add_session(db, user)
    run = add_run(
        db,
        user=user,
        status=RunStatus.CRASHED,
        session_id=session.id,
        backend_id=backend.id,
        project_id=project.id,
        exit_code=None,
    )

    class _StillRunningClient:
        def __init__(self) -> None:
            self.calls = 0

        def tail(
            self, job_id: str, workdir: str, stream: str, offset: int
        ) -> TailResponse:
            self.calls += 1
            if self.calls > 2:
                msg = "must not keep polling a still-running job"
                raise AssertionError(msg)
            if self.calls == 1:
                return TailResponse(
                    stream="console",
                    offset=offset,
                    next_offset=12,
                    data="still going\n",
                    exited=False,
                )
            return TailResponse(
                stream="console", offset=offset, next_offset=12, data="", exited=False
            )

    monkeypatch.setattr(
        app.state.backend_registry,
        "get_backend",
        lambda _bid: _StillRunningClient(),
    )

    asyncio.run(
        resume_module.start_resume_turn(
            run.id, app.state.backend_registry, app.state.turns
        )
    )

    session = db.get(AgentSession, session.id)
    db.refresh(session)
    text = session.messages[0].parts["parts"][0]["text"]
    assert "still going" in text


def test_resume_failed_run_log_fetch_failure_degrades(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    backend = add_backend(db)
    session = add_session(db, user)
    run = add_run(
        db,
        user=user,
        status=RunStatus.CRASHED,
        session_id=session.id,
        backend_id=backend.id,
        exit_code=1,
    )

    monkeypatch.setattr(app.state.backend_registry, "get_backend", lambda _bid: None)

    asyncio.run(
        resume_module.start_resume_turn(
            run.id, app.state.backend_registry, app.state.turns
        )
    )

    session = db.get(AgentSession, session.id)
    db.refresh(session)
    text = session.messages[0].parts["parts"][0]["text"]
    assert "logs unavailable" in text


def test_resume_failed_local_run_reads_the_log_tail_from_prefect(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A local run has no Snakedispatch client; its log lives in Prefect."""
    from prefect import flow, get_run_logger
    from prefect.client.orchestration import get_client
    from prefect.flow_engine import run_flow

    @flow(name="test-agent-resume-log-flow")
    def _failing_flow() -> None:
        get_run_logger().info("boom: it failed")
        msg = "boom"
        raise RuntimeError(msg)

    with get_client(sync_client=True) as client:
        flow_run = client.create_flow_run(_failing_flow)
    try:
        run_flow(_failing_flow, flow_run=flow_run)
    except RuntimeError:
        pass

    calls = _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    session = add_session(db, user)
    run_id = flow_run.id
    run = Run(
        id=run_id,
        user_id=user.id,
        backend_id=None,
        workflow="pypsa-eur",
        status=RunStatus.FAILED,
        exit_code=1,
        agent_session_id=session.id,
    )
    db.add(run)
    db.commit()

    asyncio.run(
        resume_module.start_resume_turn(
            run.id, app.state.backend_registry, app.state.turns
        )
    )

    session = db.get(AgentSession, session.id)
    db.refresh(session)
    text = session.messages[0].parts["parts"][0]["text"]
    assert "Recent logs:" in text
    assert "boom: it failed" in text
    assert len(calls) == 1


def test_resume_deleted_session_is_skipped(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P3: SQLite does not enforce SET NULL, so a run can point at a gone session."""
    calls = _capture_start_turn(app, monkeypatch)
    user = add_user(db)
    ghost_session_id = uuid.uuid4()
    run = add_run(
        db, user=user, status=RunStatus.COMPLETED, session_id=ghost_session_id
    )

    asyncio.run(
        resume_module.start_resume_turn(
            run.id, app.state.backend_registry, app.state.turns
        )
    )

    assert calls == []
    assert db.query(AgentMessage).count() == 0


# --- bundle-run settlement wiring ------------------------------------------


def test_cancelled_bundle_run_is_not_resumed(app: FastAPI, db: Session) -> None:
    user = add_user(db)
    session = add_session(db, user)
    add_run(
        db, user=user, status=RunStatus.CANCELLED, session_id=session.id, kind="bundle"
    )

    assert resume_module.find_pending_resumes() == []


def test_study_run_resume_text_never_calls_settle_bundle_run(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _capture_start_turn(app, monkeypatch)

    def _boom(*_args: object, **_kwargs: object) -> str:
        msg = "settle_bundle_run must not run for a study-kind run"
        raise AssertionError(msg)

    monkeypatch.setattr(resume_module, "settle_bundle_run", _boom)
    user = add_user(db)
    session = add_session(db, user)
    run = add_run(db, user=user, status=RunStatus.COMPLETED, session_id=session.id)

    asyncio.run(
        resume_module.start_resume_turn(
            run.id, app.state.backend_registry, app.state.turns
        )
    )

    session = db.get(AgentSession, session.id)
    db.refresh(session)
    text = session.messages[0].parts["parts"][0]["text"]
    assert "Bundle verdict" not in text
    assert len(calls) == 1


def test_bundle_run_resume_text_includes_settlement_block(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _capture_start_turn(app, monkeypatch)
    settle_calls: list[Run] = []

    def _fake_settle(_db: Session, run: Run) -> str:
        settle_calls.append(run)
        return "Bundle verdict: pass\nManifest: runs/1/manifest.json (session artifact)"

    monkeypatch.setattr(resume_module, "settle_bundle_run", _fake_settle)
    user = add_user(db)
    session = add_session(db, user)
    run = add_run(
        db,
        user=user,
        status=RunStatus.COMPLETED,
        session_id=session.id,
        kind="bundle",
        configfile=f".pypsa-app/sessions/{session.id}/runs/1/config.yaml",
    )

    asyncio.run(
        resume_module.start_resume_turn(
            run.id, app.state.backend_registry, app.state.turns
        )
    )

    session = db.get(AgentSession, session.id)
    db.refresh(session)
    text = session.messages[0].parts["parts"][0]["text"]
    assert "Bundle verdict: pass" in text
    assert "Manifest: runs/1/manifest.json (session artifact)" in text
    assert len(settle_calls) == 1
    assert settle_calls[0].id == run.id
    assert len(calls) == 1
