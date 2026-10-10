"""Turn buffer replay and turn runner persistence."""

import asyncio
import contextlib
import json
import subprocess
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from sqlalchemy.orm import Session

import pypsa_app.backend.services.agent.turns as turns
from agent.loop import turn_events
from agent.tools import agent as agent_instance
from agent_contract.schemas import TurnRequest, role_config
from pypsa_app.backend import runtime_settings
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    AgentMessage,
    AgentModel,
    AgentRun,
    AgentSession,
    BackendType,
    ComputeBackendRow,
    MessageStatus,
    Network,
    Project,
    ProjectMember,
    ProjectRole,
    TitleSource,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.schemas.agent import AgentSessionResponse
from pypsa_app.backend.services.agent import llm
from pypsa_app.backend.services.agent.client import TurnEvent
from pypsa_app.backend.services.agent.errors import AgentServiceError
from pypsa_app.backend.services.agent.session import (
    apply_generated_title,
    first_exchange,
)
from pypsa_app.backend.services.agent.skills import close_study
from pypsa_app.backend.services.agent.status import settle_message
from pypsa_app.backend.services.agent.turn_open import open_spec
from pypsa_app.backend.services.agent.turn_spec import build_turn_request
from pypsa_app.backend.services.agent.turns import TurnBuffer, TurnRegistry
from pypsa_app.backend.services.projects.workflow import (
    WorkflowStatusInfo,
    default_workflow_url,
)
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent import make_turn_spec
from tests.helpers.agent_llm import seed_agent_models, stub_models_fetch
from tests.helpers.users import add_project, admin_user
from tests.test_agent_service_loop import _request

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


@pytest.fixture
def registry() -> TurnRegistry:
    """A fresh registry per test, isolated from any other test's turns."""
    return TurnRegistry()


@pytest.fixture(autouse=True)
def _no_clone_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read every turn's workflow status as absent, instead of asking a
    Prefect none of these tests starts. A test that cares overrides it."""

    async def absent(project: Project) -> WorkflowStatusInfo:
        return WorkflowStatusInfo(
            status="absent",
            error=None,
            workflow_url=project.workflow_url,
            workflow_sha=None,
            branch=None,
        )

    monkeypatch.setattr(turns, "workflow_status", absent)


@pytest.fixture(autouse=True)
def _isolate_discovery():
    """Empty the discovery cache each side of a test. Deliberately no default
    stub, since some tests below need the assistant unconfigured on purpose,
    so readiness is opt-in per test through `_ready_model`."""
    llm._discovery_cache.clear()
    yield
    llm._discovery_cache.clear()


def _ready_model(db: Session, monkeypatch: pytest.MonkeyPatch, *ids: str) -> None:
    """Resolve a connection and curate `ids` (one placeholder model by
    default) as the fetched, enabled allowlist `_model_block` reads, the
    precondition every payload-building test below needs before the model
    block resolves instead of raising the 503 "no assistant model" error.
    A no-op past the first call on a given db/test, so a test that runs
    several turns through the same session can call it once per turn
    without re-seeding the same rows.
    """
    resolved = ids or ("default-model",)
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    stub_models_fetch(monkeypatch, {"data": [{"id": i} for i in resolved]})
    if db.query(AgentModel).first() is None:
        seed_agent_models(db, *resolved)


async def test_two_registries_do_not_share_turns(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reason for the move: no module-global dict to leak between instances."""
    test_user, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "hi"})
        await asyncio.Event().wait()  # blocks until the task is cancelled

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry_a = TurnRegistry()
    registry_b = TurnRegistry()
    registry_a.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )

    assert msg.id in registry_a.active
    assert msg.id not in registry_b.active
    assert registry_a.get_buffer(msg.id) is not None
    assert registry_b.get_buffer(msg.id) is None
    assert registry_b.cancel(msg.id) is False

    # Let the task actually start streaming (reach the blocking await inside
    # fake_stream) before cancelling it, so the cancellation lands inside
    # _run_turn's try/except and its cleanup actually runs.
    await asyncio.sleep(0.01)
    assert registry_a.cancel(msg.id) is True
    task = registry_a.task(msg.id)
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)

    assert msg.id not in registry_a.active


def add_user(
    db: Session,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=status)
    db.add(user)
    db.commit()
    return user


def seed_streaming_message(db: Session) -> tuple[User, AgentSession, AgentMessage]:
    test_user = add_user(db)
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=test_user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(user_id=test_user.id, name="x", project_id=project.id)
    db.add(session)
    db.flush()
    msg = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add(msg)
    db.commit()
    return test_user, session, msg


def seed_first_exchange_session(
    db: Session,
    user_text: str = "What is the peak load?",
    *,
    project_name_is_default: bool = False,
    member_role: ProjectRole = ProjectRole.OWNER,
) -> tuple[User, AgentSession, AgentMessage]:
    """A session shaped exactly like a fresh first exchange, one user message
    then a streaming assistant message, still under its app-set default
    name. ``project_name_is_default`` opts the project into the same
    still-default-named eligibility the session's own titling guard checks,
    so a titling test can drive the project-naming branch too."""
    test_user = add_user(db)
    project = Project(name="p", name_is_default=project_name_is_default)
    project.members.append(ProjectMember(user_id=test_user.id, role=member_role))
    db.add(project)
    db.flush()
    session = AgentSession(
        user_id=test_user.id, name=DEFAULT_SESSION_NAME, project_id=project.id
    )
    db.add(session)
    db.flush()
    db.add(
        AgentMessage(
            session_id=session.id,
            role="user",
            parts={"version": 1, "parts": [{"type": "text", "text": user_text}]},
        )
    )
    msg = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add(msg)
    db.commit()
    return test_user, session, msg


def test_build_turn_request_app_base_url_local_mode_uses_pinned_env_url(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(turns.settings, "mode", "local")
    monkeypatch.setenv("PYPSA_APP_LOCAL_APP_URL", "http://127.0.0.1:9000")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec())
    assert request.app.base_url == "http://127.0.0.1:9000"
    assert request.local_mode is True


def test_build_turn_request_app_base_url_local_mode_without_env_var_raises(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Absent the pinned env var, local mode refuses instead of guessing at
    the vite dev-server port."""
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(turns.settings, "mode", "local")
    monkeypatch.delenv("PYPSA_APP_LOCAL_APP_URL", raising=False)
    _ready_model(db, monkeypatch)
    with pytest.raises(AgentServiceError) as exc_info:
        build_turn_request(db, make_turn_spec())
    assert exc_info.value.status_code == 503
    assert "pypsa-app" in exc_info.value.detail


def test_build_turn_request_app_base_url_server_mode_uses_agent_app_url(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(turns.settings, "mode", "server")
    monkeypatch.setattr(turns.settings, "agent_app_url", "http://api:8000")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec())
    assert request.app.base_url == "http://api:8000"
    assert request.local_mode is False


async def test_local_turn_payload_uses_the_pinned_env_url_not_the_request(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Local mode dials the URL the CLI pinned at boot, never the address the
    browser happened to reach the app on."""
    monkeypatch.setenv("PYPSA_APP_LOCAL_APP_URL", "http://127.0.0.1:9200")
    local_app = app_factory(
        (agent_router, AGENT_PREFIX), agent_service_secret="test-secret"
    )
    with new_session() as db:
        _ready_model(db, monkeypatch, "m1")
        project_id = str(add_project(db, admin_user(db)).id)

    captured: dict = {}

    async def fake_stream(payload):
        captured.update(payload.model_dump(mode="json"))
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)

    transport = httpx.ASGITransport(app=local_app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        created = await client.post(
            f"{AGENT_PREFIX}/sessions/",
            json={"name": "chat", "project_id": project_id},
        )
        session_id = created.json()["id"]
        r = await client.post(
            f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "hi"}
        )
        assert r.status_code == 200
        # The turn may already have finished and popped itself, so await it
        # only if it is still registered; either way fake_stream has captured.
        task = local_app.state.turns.task(uuid.UUID(r.json()["message_id"]))
        if task is not None:
            await asyncio.wait_for(task, 5)

    # The client reached the app at http://testserver, but the payload must
    # carry the pinned env var instead.
    assert captured["app"]["base_url"] == "http://127.0.0.1:9200"


async def test_fresh_registry_resume_carries_the_pinned_local_url(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A resume start right after boot -- a fresh `TurnRegistry`, no prior
    interactive request ever ran through it -- still carries the pinned local
    URL, since it is read from the environment rather than cached off a
    request."""
    monkeypatch.setattr(turns.settings, "mode", "local")
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    monkeypatch.setenv("PYPSA_APP_LOCAL_APP_URL", "http://127.0.0.1:9300")
    test_user, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)

    captured: list[dict] = []

    async def fake_stream(payload):
        captured.append(payload.model_dump(mode="json"))
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)

    fresh_registry = TurnRegistry()
    fresh_registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="run finished",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    await asyncio.wait_for(fresh_registry._tasks[msg.id], 5)

    assert captured[0]["app"]["base_url"] == "http://127.0.0.1:9300"


def test_build_turn_request_exec_absent_when_disabled(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Server mode leaves exec off unless explicitly enabled.
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(turns.settings, "mode", "server")
    monkeypatch.setattr(turns.settings, "agent_app_url", "http://api:8000")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec())
    assert request.exec is None


def test_build_turn_request_exec_present_when_enabled(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    # Local mode defaults exec on.
    monkeypatch.setattr(turns.settings, "mode", "local")
    monkeypatch.setattr(turns.settings, "agent_exec_python", "/usr/bin/python3")
    monkeypatch.setattr(turns.settings, "agent_exec_timeout", 120)
    monkeypatch.setattr(turns.settings, "agent_exec_output_cap", 32768)
    monkeypatch.setattr(turns.settings, "agent_dryrun_timeout", 300)
    monkeypatch.setattr(turns.settings, "report_run_timeout", 900)
    monkeypatch.setattr(
        turns.settings,
        "default_workflow",
        "https://github.com/PyPSA/pypsa-eur",
    )
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec())
    assert request.exec.model_dump() == {
        "python": "/usr/bin/python3",
        "timeout": 120,
        "output_cap": 32768,
        "default_repo_url": default_workflow_url(),
        "dryrun_timeout": 300,
        "report_run_timeout": 900,
    }
    assert request.exec.default_repo_url == "https://github.com/PyPSA/pypsa-eur"


def test_build_turn_request_carries_the_user_id(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    user_id = uuid.uuid4()
    request = build_turn_request(db, make_turn_spec(user_id=user_id))
    assert request.user_id == str(user_id)


def test_build_turn_request_project_always_present(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every session lives in a project, so the block is never absent."""
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec())
    assert request.project is not None


def test_build_turn_request_project_maps_fields(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    project_id = uuid.uuid4()
    spec = make_turn_spec(
        project_id=project_id,
        workdir=Path("/data/projects/x"),
        workflow_url="https://github.com/PyPSA/pypsa-eur",
    )
    request = build_turn_request(db, spec)
    assert request.project.model_dump() == {
        "project_id": str(project_id),
        "workflow_url": "https://github.com/PyPSA/pypsa-eur",
        "workdir": "/data/projects/x",
        # No db to read the specs from, so the stage is the first one and
        # the workflow reads absent.
        "stage": "scoping",
        "workflow_status": "absent",
        "workflow_error": None,
        # Nor the landing state: no networks, no specs.
        "networks": [],
        "specs": None,
        "live_run_id": None,
    }


def test_build_turn_request_networks_lists_every_record_and_flags_missing(
    db: Session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    project = Project(name="p")
    db.add(project)
    db.flush()
    present_dir = tmp_path / "present"
    present_dir.mkdir()
    present = Network(
        project_id=project.id,
        filename="a.nc",
        record_path=str(present_dir),
        name="Present",
    )
    missing = Network(
        project_id=project.id,
        filename="b.nc",
        record_path=str(tmp_path / "missing"),
        name="Missing",
    )
    db.add_all([present, missing])
    db.commit()
    _ready_model(db, monkeypatch)

    spec = make_turn_spec(project_id=project.id)
    request = build_turn_request(db, spec)

    # The landing summary lists every network, the present one with its record
    # path (a sandbox mounts it read-only), the missing one flagged with none.
    by_name = {n.name: n for n in request.project.networks}
    assert set(by_name) == {"Present", "Missing"}
    assert by_name["Present"].id == str(present.id)
    assert by_name["Present"].record_path == str(present_dir)
    assert by_name["Present"].record_missing is False
    assert by_name["Present"].new_since_reply is False
    assert by_name["Missing"].record_path is None
    assert by_name["Missing"].record_missing is True


def _add_backend_row(
    db: Session, name: str, type_: BackendType = BackendType.SLURM_SSH
) -> ComputeBackendRow:
    backend = ComputeBackendRow(name=name, type=type_, is_active=True)
    db.add(backend)
    db.commit()
    return backend


def test_build_turn_request_backends_flag_the_local_sentinel_default(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    admin = admin_user(db)
    _add_backend_row(db, "local", BackendType.LOCAL)
    _add_backend_row(db, "zecm")

    request = build_turn_request(db, make_turn_spec(user_id=admin.id))

    assert [b.model_dump() for b in request.backends] == [
        {"name": "local", "type": "local", "default": True},
        {"name": "zecm", "type": "slurm-ssh", "default": False},
    ]


def test_build_turn_request_backends_omit_one_allowlisted_to_someone_else(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    member = add_user(db)
    other = add_user(db)
    _add_backend_row(db, "local", BackendType.LOCAL)
    restricted = _add_backend_row(db, "zecm")
    restricted.allowlist_users.append(other)
    db.commit()

    request = build_turn_request(db, make_turn_spec(user_id=member.id))

    assert [b.name for b in request.backends] == ["local"]


def test_build_turn_request_backends_without_a_sentinel_flag_none(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    admin = admin_user(db)
    _add_backend_row(db, "one")
    _add_backend_row(db, "two")

    request = build_turn_request(db, make_turn_spec(user_id=admin.id))

    assert [b.name for b in request.backends] == ["one", "two"]
    assert not any(b.default for b in request.backends)


def test_build_turn_request_model_resolution(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch, "default-model", "other-model")
    assert (
        build_turn_request(db, make_turn_spec(model=None)).roles["chat"].model
        == "default-model"
    )
    assert (
        build_turn_request(db, make_turn_spec(model="other-model")).roles["chat"].model
        == "other-model"
    )
    # A model removed from the allowlist degrades to the default.
    stale = build_turn_request(db, make_turn_spec(model="retired-model"))
    assert stale.roles["chat"].model == "default-model"


def test_build_turn_request_model_resolves_an_enabled_but_unlisted_model(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session model with a curated, enabled row the endpoint's `/models`
    does not list still resolves, since the curated table is the allowlist
    (a proxy may serve models it does not list)."""
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    seed_agent_models(db, "default-model", "other-model")
    # The endpoint does not list "other-model", though its row is enabled.
    stub_models_fetch(monkeypatch, {"data": [{"id": "default-model"}]})

    request = build_turn_request(db, make_turn_spec(model="other-model"))

    assert request.roles["chat"].model == "other-model"


def test_build_turn_request_model_resolves_a_curated_model_when_the_fetch_fails(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed `/models` fetch must not empty the allowlist a turn already
    trusts, the session's curated, non-default model still resolves."""
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    seed_agent_models(db, "default-model", "other-model")
    stub_models_fetch(monkeypatch)  # no payload -> every fetch fails

    request = build_turn_request(db, make_turn_spec(model="other-model"))

    assert request.roles["chat"].model == "other-model"


def test_build_turn_request_roles_carry_only_chat_without_a_decision_model(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)

    request = build_turn_request(db, make_turn_spec())

    assert list(request.roles) == ["chat"]
    assert request.roles["chat"].kind == "chat"
    # No title role is assigned, so titling reuses the chat block.
    assert role_config(request.roles, "title") == request.roles["chat"]


def test_build_turn_request_roles_add_the_decision_model_on_the_connection(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_MODEL, "jev/decide")

    request = build_turn_request(db, make_turn_spec())

    decision = request.roles["decision"]
    assert decision.kind == "decision"
    assert decision.model == "jev/decide"
    assert decision.api_key == "sk-test"
    assert decision.base_url == request.roles["chat"].base_url


def test_save_connection_clears_the_decision_model_on_a_base_url_change(
    db: Session,
) -> None:
    runtime_settings.set_value(db, runtime_settings.KEY_BASE_URL, "http://a/v1")
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_MODEL, "jev/decide")

    llm.save_connection(db, {"api_key": "k"})
    assert llm.decision_model(db) == "jev/decide"

    llm.save_connection(db, {"base_url": "http://b/v1"})
    assert llm.decision_model(db) is None


def test_save_connection_strips_the_decision_model(db: Session) -> None:
    llm.save_connection(db, {"decision_model": "  jev/decide \n"})
    assert llm.decision_model(db) == "jev/decide"


def test_jev_timeout_leaves_headroom_inside_the_title_budget() -> None:
    from agent.decide import JEV_TIMEOUT_SECONDS

    assert JEV_TIMEOUT_SECONDS < turns.TITLE_TIMEOUT / 2


def test_build_turn_request_instructions_none_by_default(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec())
    assert request.instructions is None


def test_build_turn_request_instructions_forwarded(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    spec = make_turn_spec(instructions="Answer in French.")
    request = build_turn_request(db, spec)
    assert request.instructions == "Answer in French."


def test_build_turn_request_carries_the_recorded_skills(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec(skills=("study",)))

    assert request.skills == ["study"]


def test_build_turn_request_study_type_none_by_default(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec())
    assert request.study_type is None


def test_build_turn_request_study_type_forwarded(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec(study_type="capacity-expansion"))
    assert request.study_type == "capacity-expansion"


def test_build_turn_request_knowledge_root(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec())
    assert request.knowledge.root == str(turns.settings.knowledge_path)


def test_build_turn_request_monitors_default_is_empty(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec())
    assert request.monitors.model_dump() == {"armed": [], "notes": []}


def test_build_turn_request_monitors_forwarded(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    monitors = {
        "armed": [
            {
                "id": str(uuid.uuid4()),
                "kind": "run",
                "subject_id": str(uuid.uuid4()),
                "name": "n",
                "started_at": "2020-01-01T00:00:00",
                "deadline": None,
            }
        ],
        "notes": ["a note"],
    }
    request = build_turn_request(db, make_turn_spec(monitors=monitors))
    assert request.monitors.model_dump() == monitors


def test_build_turn_request_carries_message_id(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    message_id = uuid.uuid4()
    request = build_turn_request(db, make_turn_spec(message_id=message_id))
    assert request.message_id == str(message_id)


def test_turn_request_requires_message_id() -> None:
    """The wire schema rejects a payload with no message id, no default."""
    from pydantic import ValidationError

    payload = {
        "session_id": "s1",
        "prompt": "hi",
        "roles": {"chat": {"model": "m", "base_url": "http://model"}},
        "app": {"base_url": "http://app", "turn_token": "tok"},
    }
    with pytest.raises(ValidationError):
        TurnRequest.model_validate(payload)


def test_accumulator_keeps_nested_call_attribution() -> None:
    """A nested agent's call stores its agent and parent; an outer call stays bare."""
    acc = turns._PartsAccumulator()
    acc.take(TurnEvent("tool-call", {"id": "p1", "name": "plot", "args": {}}))
    acc.take(
        TurnEvent(
            "tool-call",
            {
                "id": "n1",
                "name": "list_cards",
                "args": {},
                "agent": "plotter",
                "parent_id": "p1",
            },
        )
    )
    acc.take(
        TurnEvent(
            "tool-result",
            {
                "id": "n1",
                "name": "list_cards",
                "summary": "# INDEX",
                "agent": "plotter",
            },
        )
    )
    assert acc.parts == [
        {"type": "tool-call", "id": "p1", "name": "plot", "args": {}, "summary": ""},
        {
            "type": "tool-call",
            "id": "n1",
            "name": "list_cards",
            "args": {},
            "summary": "# INDEX",
            "agent": "plotter",
            "parent_id": "p1",
        },
    ]


def test_accumulator_stores_the_whole_result_next_to_its_preview() -> None:
    """A tool result's `result` is kept on the part, for the call route."""
    acc = turns._PartsAccumulator()
    acc.take(TurnEvent("tool-call", {"id": "c1", "name": "scope_question", "args": {}}))
    brief = {"topic": {"id": "capacity-expansion"}, "flags": ["a" * 300]}
    acc.take(
        TurnEvent(
            "tool-result",
            {"id": "c1", "name": "scope_question", "summary": "{", "result": brief},
        )
    )
    assert acc.parts[0]["summary"] == "{"
    assert acc.parts[0]["result"] == brief


def test_accumulator_leaves_result_absent_when_the_event_has_none() -> None:
    """An older event shape without `result` stores no result key at all."""
    acc = turns._PartsAccumulator()
    acc.take(TurnEvent("tool-call", {"id": "c1", "name": "x", "args": {}}))
    acc.take(TurnEvent("tool-result", {"id": "c1", "name": "x", "summary": "ok"}))
    assert "result" not in acc.parts[0]


def test_streamed_drops_a_tool_results_whole_return() -> None:
    """The browser gets the preview; every other event passes through as is."""
    result = turns._streamed(
        TurnEvent("tool-result", {"id": "c1", "summary": "ok", "result": {"big": 1}})
    )
    assert result.data == {"id": "c1", "summary": "ok"}
    text = TurnEvent("text-delta", {"delta": "hi"})
    assert turns._streamed(text) is text


def test_accumulator_folds_figure_event_into_figure_part() -> None:
    acc = turns._PartsAccumulator()
    acc.take(
        TurnEvent(
            "figure",
            {
                "figure_id": "1-capacity_mix/figure.png",
                "name": "Chart",
                "caption": "a caption",
                "media_type": "image/png",
            },
        )
    )
    assert acc.parts == [
        {
            "type": "figure",
            "figure_id": "1-capacity_mix/figure.png",
            "name": "Chart",
            "caption": "a caption",
            "media_type": "image/png",
        }
    ]


def test_accumulator_replaces_figure_part_with_same_figure_id() -> None:
    """Re-attaching a chart under the same figure_id updates the part in
    place instead of appending a second figure chip for the same edit."""
    acc = turns._PartsAccumulator()
    acc.take(TurnEvent("text-delta", {"delta": "before"}))
    acc.take(
        TurnEvent(
            "figure",
            {
                "figure_id": "1-chart.json",
                "name": "Chart",
                "caption": "v1",
                "media_type": "application/json",
            },
        )
    )
    acc.take(
        TurnEvent(
            "figure",
            {
                "figure_id": "1-chart.json",
                "name": "Chart",
                "caption": "v2",
                "media_type": "application/json",
            },
        )
    )

    figure_parts = [p for p in acc.parts if p["type"] == "figure"]
    assert figure_parts == [
        {
            "type": "figure",
            "figure_id": "1-chart.json",
            "name": "Chart",
            "caption": "v2",
            "media_type": "application/json",
        }
    ]


def test_accumulator_folds_plot_event_into_plot_part() -> None:
    acc = turns._PartsAccumulator()
    acc.take(
        TurnEvent(
            "plot",
            {
                "kind": "capacity_mix",
                "network_id": "n1",
                "chart": "bar",
                "params": {"step": "2030"},
                "option": {},
                "frame": {"columns": [], "rows": []},
                "frame_defaults": {},
                "directive": '::plot{kind="capacity_mix" network=n1}',
            },
        )
    )

    assert acc.parts == [
        {
            "type": "plot",
            "kind": "capacity_mix",
            "network_id": "n1",
            "params": {"step": "2030"},
            "directive": '::plot{kind="capacity_mix" network=n1}',
        }
    ]


def test_accumulator_folds_custom_figure_regenerate_into_one_part() -> None:
    """`create_figure` then `regenerate_figure` on the same figure_id (the
    same rule the `figure` part already follows) replaces in place instead
    of appending a second chip for the same bundle."""
    acc = turns._PartsAccumulator()
    acc.take(
        TurnEvent(
            "custom-figure",
            {
                "figure_id": "deadbeef",
                "project_id": "p1",
                "title": "Capacity mix",
                "directive": '::figure{id="deadbeef"}',
            },
        )
    )
    acc.take(
        TurnEvent(
            "custom-figure",
            {
                "figure_id": "deadbeef",
                "project_id": "p1",
                "title": "Capacity mix (refreshed)",
                "directive": '::figure{id="deadbeef"}',
            },
        )
    )

    custom_figure_parts = [p for p in acc.parts if p["type"] == "custom-figure"]
    assert custom_figure_parts == [
        {
            "type": "custom-figure",
            "figure_id": "deadbeef",
            "project_id": "p1",
            "title": "Capacity mix (refreshed)",
            "directive": '::figure{id="deadbeef"}',
        }
    ]


async def test_buffer_replays_then_tails() -> None:
    buffer = TurnBuffer()
    await buffer.append(TurnEvent("text-delta", {"delta": "a"}))

    received: list[str] = []

    async def consume() -> None:
        received.extend(
            [event.data.get("delta", event.event) async for event in buffer.subscribe()]
        )

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.01)
    await buffer.append(TurnEvent("text-delta", {"delta": "b"}))
    await buffer.close()
    await asyncio.wait_for(task, 1)
    assert received == ["a", "b"]


async def test_start_turn_passes_session_project_into_payload(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    test_user, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)
    project = Project(
        name="p",
        workflow_url="https://github.com/PyPSA/pypsa-eur",
    )
    project.members.append(ProjectMember(user_id=test_user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session.project_id = project.id
    db.commit()
    db.refresh(session)

    captured: dict = {}

    async def fake_stream(payload):
        captured.update(payload.model_dump(mode="json"))
        yield TurnEvent("done", {})

    async def fake_workflow_status(row: Project) -> WorkflowStatusInfo:
        return WorkflowStatusInfo(
            status="cloning",
            error=None,
            workflow_url=row.workflow_url,
            workflow_sha=None,
            branch=None,
        )

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(turns, "workflow_status", fake_workflow_status)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workflow_url=project.workflow_url,
            workdir=project_dir(project),
        )
    )
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    assert captured["project"] == {
        "project_id": str(project.id),
        "workflow_url": "https://github.com/PyPSA/pypsa-eur",
        "workdir": str(project_dir(project)),
        "stage": "scoping",
        # Read when the turn runs, here a clone still in flight.
        "workflow_status": "cloning",
        "workflow_error": None,
        # The landing state: no network yet, no specs written (the session
        # was minted without the route's scaffold).
        "networks": [],
        "specs": None,
        "live_run_id": None,
    }


async def test_start_turn_passes_session_instructions_into_payload(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    test_user, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)
    session.instructions = "Answer in French."
    db.commit()
    db.refresh(session)

    captured: dict = {}

    async def fake_stream(payload):
        captured.update(payload.model_dump(mode="json"))
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
            instructions=session.instructions,
        )
    )
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    assert captured["instructions"] == "Answer in French."


async def test_start_turn_passes_session_study_type_into_payload(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    test_user, session, msg = seed_streaming_message(db)
    session.study_type = "import-network"
    db.commit()
    db.refresh(session)

    captured: dict = {}

    async def fake_stream(payload):
        captured.update(payload.model_dump(mode="json"))
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    _ready_model(db, monkeypatch)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
            study_type=session.study_type,
        )
    )
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    assert captured["study_type"] == "import-network"


async def test_start_turn_passes_monitors_into_payload(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    test_user, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)

    captured: dict = {}

    async def fake_stream(payload):
        captured.update(payload.model_dump(mode="json"))
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    monitors = {
        "armed": [
            {
                "id": str(uuid.uuid4()),
                "kind": "run",
                "subject_id": str(uuid.uuid4()),
                "name": "m1",
                "started_at": "2020-01-01T00:00:00",
                "deadline": None,
            }
        ],
        "notes": [],
    }
    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
            monitors=monitors,
        )
    )
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    assert captured["monitors"] == monitors


def test_open_spec_snapshots_the_recorded_skills(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(turns.settings, "mode", "local")
    monkeypatch.setenv("PYPSA_APP_LOCAL_APP_URL", "http://127.0.0.1:9000")
    _ready_model(db, monkeypatch)
    _, session, msg = seed_streaming_message(db)
    msg.status = "completed"
    session.skills = ["study"]
    db.commit()

    spec = open_spec(
        db,
        session,
        AgentMessage(session_id=session.id, role="user", parts={}, status="completed"),
        prompt="hi",
        message_id=uuid.uuid4(),
    )

    assert spec.skills == ("study",)
    assert build_turn_request(db, spec).skills == ["study"]


def test_build_turn_request_defaults_to_no_skills(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(turns.settings, "mode", "local")
    monkeypatch.setenv("PYPSA_APP_LOCAL_APP_URL", "http://127.0.0.1:9000")
    _ready_model(db, monkeypatch)
    assert build_turn_request(db, make_turn_spec()).skills == []


def test_agent_session_response_serializes_study_type(db: Session) -> None:
    _, session, _ = seed_streaming_message(db)
    session.study_type = "asset-cost-benefit"
    db.commit()
    db.refresh(session)

    response = AgentSessionResponse.model_validate(session)

    assert response.study_type == "asset-cost-benefit"


async def test_run_turn_persists_message(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    test_user = add_user(db)
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=test_user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(user_id=test_user.id, name="x", project_id=project.id)
    db.add(session)
    db.flush()
    msg = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add(msg)
    db.commit()
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "Hel"})  # codespell:ignore hel
        yield TurnEvent("text-delta", {"delta": "lo"})
        yield TurnEvent("tool-call", {"id": "t1", "name": "list_networks", "args": {}})
        yield TurnEvent(
            "tool-result",
            {
                "id": "t1",
                "name": "list_networks",
                "summary": "2 networks",
                "result": [{"name": "a"}, {"name": "b"}],
            },
        )
        yield TurnEvent("usage", {"input_tokens": 10, "output_tokens": 5})
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    task = registry._tasks[msg.id]
    buffer = registry.get_buffer(msg.id)
    streamed = [event async for event in buffer.subscribe()]
    await asyncio.wait_for(task, 5)

    db.expire_all()
    saved = db.get(AgentMessage, msg.id)
    assert saved.status == "complete"
    assert saved.output_tokens == 5
    assert saved.completed_at is not None
    types = [p["type"] for p in saved.parts["parts"]]
    assert types == ["text", "tool-call"]
    assert saved.parts["parts"][0]["text"] == "Hello"
    assert saved.parts["parts"][1]["summary"] == "2 networks"
    # The whole return is stored with the part but never streamed to the browser.
    assert saved.parts["parts"][1]["result"] == [{"name": "a"}, {"name": "b"}]
    tool_results = [e for e in streamed if e.event == "tool-result"]
    assert len(tool_results) == 1
    assert "result" not in tool_results[0].data


async def _run_fake_turn(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    registry: TurnRegistry,
    events: list[TurnEvent],
) -> tuple[AgentSession, AgentMessage]:
    _, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        for event in events:
            yield event
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )
    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=session.user_id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    await asyncio.wait_for(registry._tasks[msg.id], 5)
    db.expire_all()
    return session, msg


def _start(call_id: str = "d1") -> TurnEvent:
    return TurnEvent(
        "delegation-start",
        {"id": call_id, "agent": "diagnostician", "parent_id": "p1", "input": "why?"},
    )


def _end(call_id: str = "d1", **extra: object) -> TurnEvent:
    data = {
        "id": call_id,
        "agent": "diagnostician",
        "parent_id": "p1",
        "status": "succeeded",
        "output": {"answer": 42},
        "error": None,
        "usage": {
            "requests": 3,
            "input_tokens": 100,
            "output_tokens": 20,
            "cache_read_tokens": 7,
            "cache_write_tokens": 2,
        },
    }
    return TurnEvent("delegation-end", data | extra)


def _load(skill: str, **extra: object) -> TurnEvent:
    return TurnEvent(
        "tool-call",
        {"id": "l1", "name": "load_skill", "args": {"skill": skill}} | extra,
    )


async def test_complete_turn_records_a_skill_load(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    session, _ = await _run_fake_turn(db, monkeypatch, registry, [_load("study")])

    assert db.get(AgentSession, session.id).skills == ["study"]


async def test_repeat_load_of_an_in_effect_skill_is_not_recorded(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    _, session, msg = seed_streaming_message(db)
    session.skills = ["study"]
    db.commit()
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield _load("study")
        yield TurnEvent(
            "tool-result",
            {
                "id": "l1",
                "name": "load_skill",
                "summary": '{"loaded": "study", "already": true}',
            },
        )
        with new_session() as other:
            other.get(AgentSession, session.id).skills = []
            other.commit()
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )
    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=session.user_id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
            skills=("study",),
        )
    )
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    db.expire_all()
    assert db.get(AgentSession, session.id).skills == []


async def test_a_load_after_a_bundle_promote_closed_the_study_reopens_it(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    _, session, msg = seed_streaming_message(db)
    session.skills = ["study"]
    db.commit()
    close_study(
        db,
        SimpleNamespace(kind="bundle", agent_session_id=session.id),  # type: ignore[arg-type]
    )
    db.commit()
    assert db.get(AgentSession, session.id).skills == []
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield _load("study")
        yield TurnEvent(
            "tool-result",
            {"id": "l1", "name": "load_skill", "summary": '{"loaded": "study"}'},
        )
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )
    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=session.user_id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    db.expire_all()
    assert db.get(AgentSession, session.id).skills == ["study"]


async def test_errored_turn_does_not_record_a_skill_load(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    session, _ = await _run_fake_turn(
        db,
        monkeypatch,
        registry,
        [_load("study"), TurnEvent("error", {"kind": "internal", "message": "x"})],
    )

    assert db.get(AgentSession, session.id).skills == []


async def test_unknown_or_delegated_skill_load_is_not_recorded(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    session, _ = await _run_fake_turn(
        db,
        monkeypatch,
        registry,
        [_load("nope"), _load("study", agent="diagnostician", parent_id="p1")],
    )

    assert db.get(AgentSession, session.id).skills == []


async def test_skills_cleared_mid_turn_stay_cleared_without_a_load(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    _, session, msg = seed_streaming_message(db)
    session.skills = ["study"]
    db.commit()
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        with new_session() as other:
            other.get(AgentSession, session.id).skills = []
            other.commit()
        yield TurnEvent("text-delta", {"delta": "hi"})
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )
    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=session.user_id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    db.expire_all()
    assert db.get(AgentSession, session.id).skills == []


async def test_run_turn_persists_tagged_tool_call_parts(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    _, msg = await _run_fake_turn(
        db,
        monkeypatch,
        registry,
        [
            TurnEvent("tool-call", {"id": "p1", "name": "delegate", "args": {}}),
            TurnEvent(
                "tool-call",
                {
                    "id": "c1",
                    "name": "read_file",
                    "args": {},
                    "agent": "diagnostician",
                    "parent_id": "p1",
                },
            ),
        ],
    )

    plain, tagged = db.get(AgentMessage, msg.id).parts["parts"]
    assert "agent" not in plain
    assert "parent_id" not in plain
    assert tagged["agent"] == "diagnostician"
    assert tagged["parent_id"] == "p1"


async def test_run_turn_persists_agent_run_row(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    session, msg = await _run_fake_turn(db, monkeypatch, registry, [_start(), _end()])

    (row,) = db.query(AgentRun).all()
    assert row.session_id == session.id
    assert row.message_id == msg.id
    assert row.agent == "diagnostician"
    assert row.parent_call_id == "p1"
    assert row.input == "why?"
    assert row.status == "succeeded"
    assert row.output == {"answer": 42}
    assert row.error is None
    assert (row.requests, row.input_tokens, row.output_tokens) == (3, 100, 20)
    assert (row.cache_read_tokens, row.cache_write_tokens) == (7, 2)
    assert row.started_at is not None
    assert row.finished_at is not None


async def test_run_turn_persists_failed_delegation(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    await _run_fake_turn(
        db,
        monkeypatch,
        registry,
        [_start(), _end(status="failed", output=None, error="boom")],
    )

    (row,) = db.query(AgentRun).all()
    assert row.status == "failed"
    assert row.error == "boom"
    assert row.output is None


def test_accumulator_stores_whether_a_delegation_was_cut_short() -> None:
    acc = turns._PartsAccumulator()
    for event in (_start("d1"), _end("d1", partial=True), _start("d2"), _end("d2")):
        acc.take(event)

    assert acc.delegations["d1"]["partial"] is True
    assert acc.delegations["d2"]["partial"] is False


async def test_run_turn_drops_delegation_without_end(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    await _run_fake_turn(db, monkeypatch, registry, [_start()])

    assert db.query(AgentRun).count() == 0


async def test_run_turn_that_lost_its_final_write_keeps_the_settled_status(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    registry: TurnRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A row another writer settled mid-turn keeps that status: the turn's own
    persist writes nothing, no delegation rows included, and says so."""
    settled_ids = []

    def settle_elsewhere(message_id) -> None:
        with new_session() as other:
            settle_message(other, message_id, MessageStatus.CANCELLED)
            other.commit()
        settled_ids.append(message_id)

    _, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        settle_elsewhere(msg.id)
        yield _start()
        yield _end()
        yield TurnEvent("text-delta", {"delta": "late"})
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )
    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=session.user_id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    with caplog.at_level("WARNING"):
        await asyncio.wait_for(registry._tasks[msg.id], 5)
    db.expire_all()

    assert settled_ids == [msg.id]
    row = db.get(AgentMessage, msg.id)
    assert row.status == MessageStatus.CANCELLED
    assert row.parts == {}
    assert db.query(AgentRun).count() == 0
    (record,) = [
        r for r in caplog.records if r.getMessage() == "Agent turn lost its final write"
    ]
    assert record.message_id == str(msg.id)


async def test_run_turn_persists_figure_part(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    test_user, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent(
            "figure",
            {
                "figure_id": "1-capacity_mix/figure.png",
                "name": "Chart",
                "caption": "",
                "media_type": "image/png",
            },
        )
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    db.expire_all()
    saved = db.get(AgentMessage, msg.id)
    figures = [p for p in saved.parts["parts"] if p["type"] == "figure"]
    assert figures == [
        {
            "type": "figure",
            "figure_id": "1-capacity_mix/figure.png",
            "name": "Chart",
            "caption": "",
            "media_type": "image/png",
        }
    ]


async def test_run_turn_persists_model_messages_and_cache_counts(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    test_user, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)
    recorded = [{"kind": "request", "parts": []}]

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "hi"})
        yield TurnEvent("history", {"messages": recorded})
        yield TurnEvent(
            "usage",
            {
                "input_tokens": 10,
                "output_tokens": 5,
                "cache_read_tokens": 3,
                "cache_write_tokens": 7,
            },
        )
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    db.expire_all()
    saved = db.get(AgentMessage, msg.id)
    assert saved.model_messages == recorded
    assert saved.cache_read_tokens == 3
    assert saved.cache_write_tokens == 7


async def test_subscriber_never_sees_the_history_event(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    test_user, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "hi"})
        yield TurnEvent("history", {"messages": [{"kind": "request", "parts": []}]})
        yield TurnEvent("usage", {"input_tokens": 1, "output_tokens": 1})
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    task = registry._tasks[msg.id]
    buffer = registry.get_buffer(msg.id)
    events = [event async for event in buffer.subscribe()]
    await asyncio.wait_for(task, 5)

    assert not any(e.event == "history" for e in events)


async def test_upstream_done_not_duplicated(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """An upstream `done` must reach subscribers exactly once, not twice."""
    test_user, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "hi"})
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    task = registry._tasks[msg.id]
    buffer = registry.get_buffer(msg.id)
    events = [event async for event in buffer.subscribe()]
    await asyncio.wait_for(task, 5)

    done_events = [event for event in events if event.event == "done"]
    assert len(done_events) == 1


async def test_done_is_emitted_only_after_the_row_is_persisted(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """A client refetches the message on `done`, so the row must already be
    complete by then: the upstream done is dropped, the runner persists, and
    only then appends its own terminal done."""
    test_user, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "hi"})
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    task = registry._tasks[msg.id]
    buffer = registry.get_buffer(msg.id)

    status_at_done: str | None = None
    async for event in buffer.subscribe():
        if event.event == "done":
            db.expire_all()
            status_at_done = db.get(AgentMessage, msg.id).status
    await asyncio.wait_for(task, 5)

    assert status_at_done == "complete"


async def test_persist_failure_still_cleans_up_registries(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """A crash in persistence must not leak the task/buffer registries."""
    test_user, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "hi"})
        yield TurnEvent("done", {})

    def broken_persist(message_id, acc):
        error_message = "db is down"
        raise RuntimeError(error_message)

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(turns, "_persist", broken_persist)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    task = registry._tasks[msg.id]
    await asyncio.wait_for(task, 5)

    assert msg.id not in registry._tasks
    assert msg.id not in registry._buffers


def _make_local_repo(tmp_path: Path) -> str:
    """A tiny local git repo with a committed Snakefile, usable as a clone source."""
    repo = tmp_path / "origin"
    repo.mkdir()

    def g(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
            cwd=repo,
            check=True,
            capture_output=True,
        )

    g("init", "-b", "master")
    (repo / "Snakefile").write_text("rule all:\n    input: []\n")
    g("add", "-A")
    g("commit", "-m", "init")
    return str(repo)


def _cloned_project(db: Session, user: User, tmp_path: Path) -> Project:
    """A project whose workdir is a real workflow clone with a pin."""
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    origin = _make_local_repo(tmp_path)
    wd = project_dir(project)
    wd.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", origin, str(wd)], check=True, capture_output=True)
    # What clone_workflow leaves behind, so the app dir never dirties the tree.
    (wd / ".git" / "info" / "exclude").write_text(".pypsa-app/\n")
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=wd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    project.workflow_url = origin
    project.workflow_sha = head
    db.commit()
    db.refresh(project)
    return project


async def test_empty_model_list_ends_turn_with_service_error(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """No configured model must refuse the turn instead of crashing on allowed[0]."""
    test_user, session, msg = seed_streaming_message(db)

    # No connection resolves (no api key, no saved/env base url) and nothing
    # is curated, so `allowed_models` is empty with no fetch attempted.
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    buffer = registry.get_buffer(msg.id)
    task = registry._tasks[msg.id]
    await asyncio.wait_for(task, 5)
    events = [event async for event in buffer.subscribe()]

    assert [e.event for e in events] == ["error", "done"]
    error = events[0]
    assert error.data["kind"] == "service"
    assert "model" in error.data["message"].lower()

    db.expire_all()
    saved = db.get(AgentMessage, msg.id)
    assert saved.status == "error"
    assert saved.parts["error"] == error.data["message"]
    assert msg.id not in registry._tasks
    assert msg.id not in registry._buffers


async def test_build_turn_request_failure_ends_turn_with_internal_error(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """A crash while assembling the request must go through the error/done path."""
    test_user, session, msg = seed_streaming_message(db)

    def broken_build_turn_request(*args, **kwargs):
        error_message = "request boom"
        raise RuntimeError(error_message)

    monkeypatch.setattr(turns, "build_turn_request", broken_build_turn_request)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    buffer = registry.get_buffer(msg.id)
    task = registry._tasks[msg.id]
    await asyncio.wait_for(task, 5)
    events = [event async for event in buffer.subscribe()]

    assert [e.event for e in events] == ["error", "done"]
    error = events[0]
    assert error.data["kind"] == "internal"
    assert error.data["message"] == "RuntimeError: request boom"

    db.expire_all()
    saved = db.get(AgentMessage, msg.id)
    assert saved.status == "error"
    assert saved.parts["error"] == "RuntimeError: request boom"


def test_an_agent_error_event_is_kept_as_the_messages_error_line() -> None:
    """The agent's own error event (a provider refusal) settles the stored
    message as an error carrying that line, so a reload shows the reason."""
    acc = turns._PartsAccumulator()
    acc.take(TurnEvent("text-delta", {"delta": "partial"}))
    acc.take(
        TurnEvent("error", {"kind": "provider", "message": "The provider returned 400"})
    )

    assert acc.status == "error"
    assert acc.error == "The provider returned 400"


async def test_generic_failure_message_is_truncated_and_typed(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """A generic exception's message is capped at 500 chars and typed by class name."""
    test_user, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "hi"})
        error_message = "x" * 600
        raise ValueError(error_message)
        yield  # pragma: no cover, unreachable, keeps this an async generator

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    buffer = registry.get_buffer(msg.id)
    task = registry._tasks[msg.id]
    await asyncio.wait_for(task, 5)
    events = [event async for event in buffer.subscribe()]

    error = next(e for e in events if e.event == "error")
    assert error.data["kind"] == "internal"
    assert len(error.data["message"]) <= 500
    assert error.data["message"].startswith("ValueError: ")


async def _run_stream(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    registry: TurnRegistry,
    session: AgentSession,
    msg: AgentMessage,
    user: User,
    fake_stream,
) -> list[TurnEvent]:
    """Start a turn, drain its buffer, and return the replayed events."""
    _ready_model(db, monkeypatch)
    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )
    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=project_dir(session.project),
        )
    )
    task = registry._tasks[msg.id]
    buffer = registry.get_buffer(msg.id)
    events = [event async for event in buffer.subscribe()]
    await asyncio.wait_for(task, 5)
    return events


async def test_editing_turn_snapshots_tree_and_emits_change_card(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    user = add_user(db)
    project = _cloned_project(db, user, tmp_path)
    session = AgentSession(user_id=user.id, name="x", project_id=project.id)
    db.add(session)
    db.flush()
    msg = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add(msg)
    db.commit()

    snakefile = project_dir(project) / "Snakefile"

    async def fake_stream(payload):
        snakefile.write_text("rule all:\n    input: []\n    output: []\n")
        yield TurnEvent("text-delta", {"delta": "edited"})
        yield TurnEvent("done", {})

    events = await _run_stream(
        db, monkeypatch, registry, session, msg, user, fake_stream
    )

    assert any(e.event == "change-card" for e in events)

    db.expire_all()
    saved = db.get(AgentMessage, msg.id)
    assert saved.tree_sha is not None
    cards = [p for p in saved.parts["parts"] if p["type"] == "change-card"]
    assert len(cards) == 1
    entry = next(f for f in cards[0]["files"] if f["path"] == "Snakefile")
    assert entry["status"] == "modified"
    assert entry["additions"] == 1
    assert entry["deletions"] == 0
    assert cards[0]["to_tree"] == saved.tree_sha


async def test_no_change_turn_stores_tree_but_no_card(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    user = add_user(db)
    project = _cloned_project(db, user, tmp_path)
    session = AgentSession(user_id=user.id, name="x", project_id=project.id)
    db.add(session)
    db.flush()
    msg = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add(msg)
    db.commit()

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "no edits"})
        yield TurnEvent("done", {})

    events = await _run_stream(
        db, monkeypatch, registry, session, msg, user, fake_stream
    )

    assert not any(e.event == "change-card" for e in events)
    db.expire_all()
    saved = db.get(AgentMessage, msg.id)
    assert saved.tree_sha is not None
    assert not any(p["type"] == "change-card" for p in saved.parts["parts"])


async def test_consecutive_edits_chain_from_previous_tree(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    user = add_user(db)
    project = _cloned_project(db, user, tmp_path)
    session = AgentSession(user_id=user.id, name="x", project_id=project.id)
    db.add(session)
    db.commit()
    snakefile = project_dir(project) / "Snakefile"

    def _seed_msg() -> AgentMessage:
        m = AgentMessage(
            session_id=session.id, role="assistant", parts={}, status="streaming"
        )
        db.add(m)
        db.commit()
        return m

    msg1 = _seed_msg()

    async def stream1(payload):
        snakefile.write_text("rule all:\n    input: [1]\n")
        yield TurnEvent("done", {})

    await _run_stream(db, monkeypatch, registry, session, msg1, user, stream1)
    db.expire_all()
    tree1 = db.get(AgentMessage, msg1.id).tree_sha

    msg2 = _seed_msg()

    async def stream2(payload):
        snakefile.write_text("rule all:\n    input: [1, 2]\n")
        yield TurnEvent("done", {})

    await _run_stream(db, monkeypatch, registry, session, msg2, user, stream2)
    db.expire_all()
    saved2 = db.get(AgentMessage, msg2.id)
    cards = [p for p in saved2.parts["parts"] if p["type"] == "change-card"]
    assert len(cards) == 1
    assert cards[0]["from_tree"] == tree1
    assert cards[0]["to_tree"] == saved2.tree_sha


async def test_regenerated_attempt_diffs_from_the_prompt_base(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """A regenerated reply's card diffs from the tree before its prompt, not
    from the superseded attempt's resulting tree."""
    user = add_user(db)
    project = _cloned_project(db, user, tmp_path)
    session = AgentSession(user_id=user.id, name="x", project_id=project.id)
    db.add(session)
    db.commit()
    snakefile = project_dir(project) / "Snakefile"
    t = datetime(2026, 1, 1)  # noqa: DTZ001

    def _seed(
        role: str, minute: int, prompt: AgentMessage | None = None, **kw: Any
    ) -> AgentMessage:
        m = AgentMessage(
            session_id=session.id,
            role=role,
            parts={},
            status="streaming" if role == "assistant" else "complete",
            prompt_id=prompt.id if prompt is not None else None,
            created_at=t + timedelta(minutes=minute),
            **kw,
        )
        db.add(m)
        db.commit()
        return m

    async def edit(content: str, msg: AgentMessage) -> str:
        async def stream(payload):
            snakefile.write_text(content)
            yield TurnEvent("done", {})

        await _run_stream(db, monkeypatch, registry, session, msg, user, stream)
        db.expire_all()
        return db.get(AgentMessage, msg.id).tree_sha

    p1 = _seed("user", 0)
    tree0 = await edit("rule all:\n    input: [0]\n", _seed("assistant", 1, p1))
    p2 = _seed("user", 2)
    attempt = _seed("assistant", 3, p2)
    tree1 = await edit("rule all:\n    input: [1]\n", attempt)
    assert tree1 != tree0

    attempt.active = False
    db.commit()
    retry = _seed("assistant", 4, p2)
    tree2 = await edit("rule all:\n    input: [2]\n", retry)

    cards = [
        p
        for p in db.get(AgentMessage, retry.id).parts["parts"]
        if p["type"] == "change-card"
    ]
    assert len(cards) == 1
    assert cards[0]["from_tree"] == tree0
    assert cards[0]["to_tree"] == tree2


async def test_session_without_a_clone_skips_snapshot(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """The session's project exists (every session has one), but nothing has
    ever cloned its workflow, so there is no tree to snapshot."""
    test_user, session, msg = seed_streaming_message(db)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "hi"})
        yield TurnEvent("done", {})

    events = await _run_stream(
        db, monkeypatch, registry, session, msg, test_user, fake_stream
    )

    assert not any(e.event == "change-card" for e in events)
    db.expire_all()
    saved = db.get(AgentMessage, msg.id)
    assert saved.status == "complete"
    assert saved.tree_sha is None


async def test_snapshot_failure_never_fails_the_turn(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    user = add_user(db)
    project = _cloned_project(db, user, tmp_path)
    session = AgentSession(user_id=user.id, name="x", project_id=project.id)
    db.add(session)
    db.flush()
    msg = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add(msg)
    db.commit()

    # Corrupt the clone so snapshot_tree blows up while a .git still exists
    # (so has_workflow stays True and we exercise the swallow path).
    import shutil

    git_dir = project_dir(project) / ".git"
    shutil.rmtree(git_dir)
    git_dir.mkdir()

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "hi"})
        yield TurnEvent("done", {})

    events = await _run_stream(
        db, monkeypatch, registry, session, msg, user, fake_stream
    )

    assert not any(e.event == "change-card" for e in events)
    db.expire_all()
    saved = db.get(AgentMessage, msg.id)
    assert saved.status == "complete"
    assert saved.tree_sha is None
    assert msg.id not in registry._tasks
    assert msg.id not in registry._buffers


async def test_double_cancel_does_not_abort_cleanup(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """A second cancel() during cleanup must no-op instead of re-cancelling."""
    test_user, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "Hel"})  # codespell:ignore hel
        await asyncio.Event().wait()  # blocks until the task is cancelled

    recancel_results: list[bool] = []
    original_append = TurnBuffer.append

    async def append_and_recancel(self: TurnBuffer, event: TurnEvent) -> None:
        if event.event == "error" and event.data.get("kind") == "cancelled":
            # Simulate a second, concurrent cancel request arriving while
            # the first cancellation is still being handled.
            recancel_results.append(registry.cancel(msg.id))
        await original_append(self, event)

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(TurnBuffer, "append", append_and_recancel)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    task = registry._tasks[msg.id]
    await asyncio.sleep(0.01)
    assert registry.cancel(msg.id) is True

    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)

    assert recancel_results == [False]
    assert msg.id not in registry._tasks
    assert msg.id not in registry._buffers

    db.expire_all()
    saved = db.get(AgentMessage, msg.id)
    assert saved.status == "cancelled"


async def test_run_turn_titles_the_session_after_a_completed_first_reply(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """The project's `name_is_default` flag is clear by default here, so only
    the session gets named: the `title` event's `project_name` is null and
    the project itself is never written."""
    test_user, session, msg = seed_first_exchange_session(db)
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "It is 80 GW."})
        yield TurnEvent("done", {})

    async def fake_request_title(payload):
        return "Peak load analysis"

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(turns, "request_title", fake_request_title)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    buffer = registry.get_buffer(msg.id)
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    events = [event async for event in buffer.subscribe()]
    title_event = next(e for e in events if e.event == "title")
    assert title_event.data == {
        "session_title": "Peak load analysis",
        "project_name": None,
        "project_id": str(session.project_id),
    }

    with new_session() as fresh:
        saved_session = fresh.get(AgentSession, session.id)
        assert saved_session.name == "Peak load analysis"
        fresh_project = fresh.get(Project, session.project_id)
        assert fresh_project.name == "p"
        assert fresh_project.name_is_default is False


async def test_run_turn_titles_the_session_and_a_default_named_project(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """A project still under its app-set default name gets named alongside
    the session, both requests firing concurrently and both applied names
    landing in the `title` event."""
    test_user, session, msg = seed_first_exchange_session(
        db, project_name_is_default=True
    )
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "It is 80 GW."})
        yield TurnEvent("done", {})

    async def fake_request_title(payload):
        return "Peak load analysis" if payload["kind"] == "session" else "Load Study"

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(turns, "request_title", fake_request_title)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    buffer = registry.get_buffer(msg.id)
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    events = [event async for event in buffer.subscribe()]
    title_event = next(e for e in events if e.event == "title")
    assert title_event.data == {
        "session_title": "Peak load analysis",
        "project_name": "Load Study",
        "project_id": str(session.project_id),
    }

    with new_session() as fresh:
        saved_session = fresh.get(AgentSession, session.id)
        assert saved_session.name == "Peak load analysis"
        fresh_project = fresh.get(Project, session.project_id)
        assert fresh_project.name == "Load Study"
        assert fresh_project.name_is_default is False


async def test_run_turn_names_the_project_for_a_non_owner_member(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """The write is a direct service call, with no route and no role check,
    so an editor's (not the owner's) first exchange still names the
    project."""
    test_user, session, msg = seed_first_exchange_session(
        db, project_name_is_default=True, member_role=ProjectRole.EDITOR
    )
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "It is 80 GW."})
        yield TurnEvent("done", {})

    async def fake_request_title(payload):
        return "Peak load analysis" if payload["kind"] == "session" else "Load Study"

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(turns, "request_title", fake_request_title)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    with new_session() as fresh:
        fresh_project = fresh.get(Project, session.project_id)
        assert fresh_project.name == "Load Study"
        assert fresh_project.name_is_default is False


async def test_run_turn_project_rename_wins_over_titling_in_flight(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """`apply_generated_project_name` re-reads the project's flag at write
    time, so a rename (which clears the flag) committed while the project
    title call is still in flight wins: the event's `project_name` is null
    and the user's own name is intact, while the session still gets named."""
    test_user, session, msg = seed_first_exchange_session(
        db, project_name_is_default=True
    )
    _ready_model(db, monkeypatch)
    renamed = asyncio.Event()

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "It is 80 GW."})
        yield TurnEvent("done", {})

    async def fake_request_title(payload):
        if payload["kind"] == "project":
            await renamed.wait()
            return "Load Study"
        return "Peak load analysis"

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(turns, "request_title", fake_request_title)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    task = registry._tasks[msg.id]
    buffer = registry.get_buffer(msg.id)

    # Give the task time to reach the blocking await in the project branch,
    # so the rename lands while that call is genuinely in flight.
    await asyncio.sleep(0.01)
    with new_session() as renaming:
        renamed_project = renaming.get(Project, session.project_id)
        renamed_project.name = "User's project"
        renamed_project.name_is_default = False
        renaming.commit()
    renamed.set()

    await asyncio.wait_for(task, 5)

    events = [event async for event in buffer.subscribe()]
    title_event = next(e for e in events if e.event == "title")
    assert title_event.data == {
        "session_title": "Peak load analysis",
        "project_name": None,
        "project_id": str(session.project_id),
    }

    with new_session() as fresh:
        fresh_project = fresh.get(Project, session.project_id)
        assert fresh_project.name == "User's project"


async def test_run_turn_failed_project_naming_retries_on_a_later_session(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """A failing project-title call leaves `name_is_default` set, so the next
    session's first exchange in the same project retries it."""
    test_user, session, msg = seed_first_exchange_session(
        db, project_name_is_default=True
    )
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "It is 80 GW."})
        yield TurnEvent("done", {})

    async def failing_request_title(payload):
        if payload["kind"] == "project":
            raise AgentServiceError(503, "Agent service is unreachable")
        return "Peak load analysis"

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(turns, "request_title", failing_request_title)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    with new_session() as fresh:
        fresh_project = fresh.get(Project, session.project_id)
        assert fresh_project.name == "p"
        assert fresh_project.name_is_default is True

    second_session = AgentSession(
        user_id=test_user.id, name=DEFAULT_SESSION_NAME, project_id=session.project_id
    )
    db.add(second_session)
    db.flush()
    db.add(
        AgentMessage(
            session_id=second_session.id,
            role="user",
            parts={
                "version": 1,
                "parts": [{"type": "text", "text": "and next month?"}],
            },
        )
    )
    second_msg = AgentMessage(
        session_id=second_session.id, role="assistant", parts={}, status="streaming"
    )
    db.add(second_msg)
    db.commit()

    async def succeeding_request_title(payload):
        return "Peak load analysis" if payload["kind"] == "session" else "Load Study"

    monkeypatch.setattr(turns, "request_title", succeeding_request_title)

    registry.start(
        make_turn_spec(
            session_id=second_session.id,
            message_id=second_msg.id,
            user_id=test_user.id,
            history=[],
            prompt="and next month?",
            project_id=second_session.project_id,
            workdir=Path("/data/x"),
        )
    )
    await asyncio.wait_for(registry._tasks[second_msg.id], 5)

    with new_session() as fresh:
        fresh_project = fresh.get(Project, session.project_id)
        assert fresh_project.name == "Load Study"
        assert fresh_project.name_is_default is False


async def test_run_turn_emits_done_before_a_slow_title_call_finishes(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """`done` must reach subscribers even while titling is still in flight: the
    SSE client acts on `done` to finalize the message, and titling must never
    hold that signal open for a model round-trip."""
    test_user, session, msg = seed_first_exchange_session(db)
    _ready_model(db, monkeypatch)
    proceed = asyncio.Event()

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "It is 80 GW."})
        yield TurnEvent("done", {})

    async def fake_request_title(payload):
        await proceed.wait()
        return "Peak load analysis"

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(turns, "request_title", fake_request_title)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    task = registry._tasks[msg.id]
    buffer = registry.get_buffer(msg.id)

    async def _drain_until_done() -> list[TurnEvent]:
        collected: list[TurnEvent] = []
        async for event in buffer.subscribe():
            collected.append(event)
            if event.event == "done":
                return collected
        return collected

    events = await asyncio.wait_for(_drain_until_done(), 5)

    # done arrived while the title call is still blocked, proving titling
    # cannot hold the turn's completion signal open.
    assert [e.event for e in events] == ["text-delta", "done"]
    assert not task.done()

    proceed.set()
    await asyncio.wait_for(task, 5)

    # Only the stream's close was delayed: the title event still lands, and
    # a full replay now ends with it.
    replayed = [event async for event in buffer.subscribe()]
    assert [e.event for e in replayed] == ["text-delta", "done", "title"]


async def test_reconnect_replay_ends_with_done_then_title(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """A client reconnecting after the turn finished replays the buffer from
    the start; `done` still precedes `title`."""
    test_user, session, msg = seed_first_exchange_session(db)
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "It is 80 GW."})
        yield TurnEvent("done", {})

    async def fake_request_title(payload):
        return "Peak load analysis"

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(turns, "request_title", fake_request_title)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    buffer = registry.get_buffer(msg.id)
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    replayed = [event async for event in buffer.subscribe()]
    assert [e.event for e in replayed] == ["text-delta", "done", "title"]


async def test_run_turn_skips_titling_a_session_past_its_first_exchange(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """A second turn's session already has 4 messages after this one lands,
    so `first_exchange` no longer matches and the client is never called."""
    test_user, session, first_msg = seed_first_exchange_session(db)
    _ready_model(db, monkeypatch)
    first_msg.status = "complete"
    first_msg.parts = {
        "version": 1,
        "parts": [{"type": "text", "text": "It is 80 GW."}],
    }
    db.add(
        AgentMessage(
            session_id=session.id,
            role="user",
            parts={"version": 1, "parts": [{"type": "text", "text": "and now?"}]},
        )
    )
    second_msg = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add(second_msg)
    db.commit()

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "Anything else?"})
        yield TurnEvent("done", {})

    calls: list[dict] = []

    async def fake_request_title(payload):
        calls.append(payload)
        return "Should never be used"

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(turns, "request_title", fake_request_title)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=second_msg.id,
            user_id=test_user.id,
            history=[],
            prompt="anything else?",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    buffer = registry.get_buffer(second_msg.id)
    await asyncio.wait_for(registry._tasks[second_msg.id], 5)

    assert calls == []
    events = [event async for event in buffer.subscribe()]
    assert [e.event for e in events] == ["text-delta", "done"]
    with new_session() as fresh:
        saved_session = fresh.get(AgentSession, session.id)
        assert saved_session.name == DEFAULT_SESSION_NAME


async def test_run_turn_survives_a_failing_title_call(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    registry: TurnRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failing model call leaves the derived title untouched, logs a
    WARNING carrying the session id, and still lets `done` reach the buffer."""
    test_user, session, msg = seed_first_exchange_session(db)
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "It is 80 GW."})
        yield TurnEvent("done", {})

    async def fake_request_title(payload):
        raise AgentServiceError(503, "Agent service is unreachable")

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(turns, "request_title", fake_request_title)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    task = registry._tasks[msg.id]
    buffer = registry.get_buffer(msg.id)
    with caplog.at_level("WARNING"):
        events = [event async for event in buffer.subscribe()]
        await asyncio.wait_for(task, 5)

    assert [e.event for e in events] == ["text-delta", "done"]
    assert any(
        r.levelname == "WARNING"
        and r.getMessage() == "Session title failed"
        and r.session_id == str(session.id)
        for r in caplog.records
    )

    with new_session() as fresh:
        saved_session = fresh.get(AgentSession, session.id)
        assert saved_session.name == DEFAULT_SESSION_NAME


async def test_run_turn_keeps_a_rename_committed_while_titling_is_in_flight(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    """`apply_generated_title` re-reads the session at write time, so a rename
    committed while the model call is still in flight wins over the generated
    title."""
    test_user, session, msg = seed_first_exchange_session(db)
    _ready_model(db, monkeypatch)
    renamed = asyncio.Event()

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "It is 80 GW."})
        yield TurnEvent("done", {})

    async def fake_request_title(payload):
        await renamed.wait()
        return "Peak load analysis"

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(turns, "request_title", fake_request_title)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    task = registry._tasks[msg.id]

    # Give the task time to reach the blocking await in fake_request_title, so
    # the rename lands while the model call is genuinely in flight.
    await asyncio.sleep(0.01)
    with new_session() as renaming:
        renamed_session = renaming.get(AgentSession, session.id)
        renamed_session.name = "My study"
        renamed_session.title_source = TitleSource.USER
        renaming.commit()
    renamed.set()

    await asyncio.wait_for(task, 5)

    with new_session() as fresh:
        saved_session = fresh.get(AgentSession, session.id)
        assert saved_session.name == "My study"


async def test_run_turn_skips_titling_after_an_errored_stream(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    test_user, session, msg = seed_first_exchange_session(db)
    _ready_model(db, monkeypatch)

    async def fake_stream(payload):
        yield TurnEvent("error", {"kind": "internal", "message": "boom"})
        yield TurnEvent("done", {})

    calls: list[dict] = []

    async def fake_request_title(payload):
        calls.append(payload)
        return "Should never be used"

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(turns, "request_title", fake_request_title)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    assert calls == []
    with new_session() as fresh:
        saved_session = fresh.get(AgentSession, session.id)
        assert saved_session.name == DEFAULT_SESSION_NAME


def test_accumulator_folds_two_report_refs_into_one_part() -> None:
    acc = turns._PartsAccumulator()
    for name in ("Findings", "Findings v2"):
        acc.take(TurnEvent("report-ref", {"report_id": "r1", "name": name, "x": 1}))
    acc.take(TurnEvent("report-ref", {"report_id": "r2", "name": "Other"}))
    assert acc.parts == [
        {"type": "report-ref", "report_id": "r1", "name": "Findings v2"},
        {"type": "report-ref", "report_id": "r2", "name": "Other"},
    ]


@respx.mock
async def test_run_turn_folds_two_edit_report_calls_into_one_report_ref_part(
    db: Session, monkeypatch: pytest.MonkeyPatch, registry: TurnRegistry
) -> None:
    test_user, session, msg = seed_streaming_message(db)
    _ready_model(db, monkeypatch)
    report_id = "8a3a2e6e-0000-0000-0000-000000000000"
    respx.post("http://app:8000/api/v1/agent/reports/edit").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "report_id": report_id,
                    "name": "Findings",
                    "markdown": markdown,
                    "updated_at": "t",
                    "ref": "x",
                },
            )
            for markdown in ("one", "two")
        ]
    )

    async def stream_model(messages: list, info: AgentInfo):
        if len(messages) == 1:
            yield {
                i: DeltaToolCall(
                    name="edit_report",
                    json_args=json.dumps({"old_string": "", "new_string": snippet}),
                )
                for i, snippet in enumerate(("one", "two"))
            }
        else:
            yield "Done."

    async def fake_stream(payload):
        with agent_instance.override(model=FunctionModel(stream_function=stream_model)):
            async for name, data in turn_events(_request()):
                yield TurnEvent(name, data)

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    registry.start(
        make_turn_spec(
            session_id=session.id,
            message_id=msg.id,
            user_id=test_user.id,
            history=[],
            prompt="hi",
            project_id=session.project_id,
            workdir=Path("/data/x"),
        )
    )
    await asyncio.wait_for(registry._tasks[msg.id], 5)

    db.expire_all()
    saved = db.get(AgentMessage, msg.id)
    assert [p for p in saved.parts["parts"] if p["type"] == "report-ref"] == [
        {"type": "report-ref", "report_id": report_id, "name": "Findings"}
    ]


def test_generated_title_stamps_source_and_title_set_at(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db)
    assert session.title_source == TitleSource.DERIVED
    assert session.title_set_at is None
    before = session.updated_at

    assert apply_generated_title(db, session.id, "Peak load") == "Peak load"

    db.refresh(session)
    assert session.name == "Peak load"
    assert session.title_source == TitleSource.GENERATED
    assert session.title_set_at is not None
    assert session.updated_at == before


def test_user_title_source_is_refused_forever(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db)
    session.name = "My study"
    session.title_source = TitleSource.USER
    db.commit()

    assert apply_generated_title(db, session.id, "Peak load") is None
    assert apply_generated_title(db, session.id, "Another") is None
    db.refresh(session)
    assert session.name == "My study"
    assert session.title_set_at is None


def test_custom_named_session_is_user_sourced_and_never_auto_titled(
    db: Session,
) -> None:
    _, session, msg = seed_first_exchange_session(db)
    session.name = "Chosen at creation"
    session.title_source = TitleSource.USER
    msg.status = MessageStatus.COMPLETE
    msg.parts = {"version": 1, "parts": [{"type": "text", "text": "ok"}]}
    db.commit()

    assert first_exchange(db, session.id) is None
    assert apply_generated_title(db, session.id, "Peak load") is None


def test_derived_session_is_first_exchange_eligible_until_generated(
    db: Session,
) -> None:
    _, session, msg = seed_first_exchange_session(db)
    msg.status = MessageStatus.COMPLETE
    msg.parts = {"version": 1, "parts": [{"type": "text", "text": "ok"}]}
    db.commit()
    assert first_exchange(db, session.id) is not None

    apply_generated_title(db, session.id, "Peak load")
    assert first_exchange(db, session.id) is None
