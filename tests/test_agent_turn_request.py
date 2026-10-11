"""`build_turn_request`: the enrichment of a `TurnSpec` into the wire request.

Covers the app URL, the model and role blocks, the project, exec, backend and
knowledge fields, and the skills a session carries.
"""

import uuid
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from agent_contract.schemas import TurnRequest, role_config
from pypsa_app.backend import runtime_settings
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import (
    AgentMessage,
    AgentModel,
    AgentSession,
    BackendType,
    ComputeBackendRow,
    Network,
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.services.agent import llm, turn_open
from pypsa_app.backend.services.agent.errors import AgentServiceError
from pypsa_app.backend.services.agent.turn_open import open_spec
from pypsa_app.backend.services.agent.turn_spec import TurnSpec
from pypsa_app.backend.services.agent.turn_spec import (
    build_turn_request as _build_turn_request,
)
from pypsa_app.backend.services.projects.workflow import default_workflow_url
from pypsa_app.backend.settings import API_V1_PREFIX, settings
from tests.helpers.agent import make_turn_spec
from tests.helpers.agent_llm import seed_agent_models, stub_models_fetch
from tests.helpers.users import add_project, admin_user

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


@pytest.fixture(autouse=True)
def _isolate_discovery():
    """Empty the discovery cache each side of a test. Deliberately no default
    stub, since some tests below need the assistant unconfigured on purpose,
    so readiness is opt-in per test through `_ready_model`."""
    llm._discovery_cache.clear()
    yield
    llm._discovery_cache.clear()


def build_turn_request(db: Session, spec: TurnSpec) -> TurnRequest:
    """`build_turn_request` over a spec whose session and project rows exist.

    `make_turn_spec` mints random ids, but the builder reads the session's
    stage, so seed the project and session the spec names unless the test did.
    """
    if db.get(Project, spec.project_id) is None:
        db.add(Project(id=spec.project_id, name="p"))
        db.flush()
    if db.get(AgentSession, spec.session_id) is None:
        db.add(
            AgentSession(
                id=spec.session_id, user_id=spec.user_id, project_id=spec.project_id
            )
        )
        db.flush()
    return _build_turn_request(db, spec)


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
        session_id=session.id,
        role="assistant",
        parts={},
        status="streaming",
    )
    db.add(msg)
    db.commit()
    return test_user, session, msg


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

    captured: list[TurnRequest] = []

    async def fake_start(request: TurnRequest) -> None:
        captured.append(request)

    monkeypatch.setattr(turn_open, "start_agent_turn", fake_start)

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

    # The client reached the app at http://testserver, but the payload must
    # carry the pinned env var instead.
    assert captured[0].app.base_url == "http://127.0.0.1:9200"


def test_build_turn_request_app_base_url_local_mode_uses_pinned_env_url(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(settings, "mode", "local")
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
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(settings, "mode", "local")
    monkeypatch.delenv("PYPSA_APP_LOCAL_APP_URL", raising=False)
    _ready_model(db, monkeypatch)
    with pytest.raises(AgentServiceError) as exc_info:
        build_turn_request(db, make_turn_spec())
    assert exc_info.value.status_code == 503
    assert "pypsa-app" in exc_info.value.detail


def test_build_turn_request_app_base_url_server_mode_uses_agent_app_url(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(settings, "mode", "server")
    monkeypatch.setattr(settings, "agent_app_url", "http://api:8000")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec())
    assert request.app.base_url == "http://api:8000"
    assert request.local_mode is False


def test_build_turn_request_exec_absent_when_disabled(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Server mode leaves exec off unless explicitly enabled.
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(settings, "mode", "server")
    monkeypatch.setattr(settings, "agent_app_url", "http://api:8000")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec())
    assert request.exec is None


def test_build_turn_request_exec_present_when_enabled(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    # Local mode defaults exec on.
    monkeypatch.setattr(settings, "mode", "local")
    monkeypatch.setattr(settings, "agent_exec_python", "/usr/bin/python3")
    monkeypatch.setattr(settings, "agent_exec_timeout", 120)
    monkeypatch.setattr(settings, "agent_exec_output_cap", 32768)
    monkeypatch.setattr(settings, "agent_dryrun_timeout", 300)
    monkeypatch.setattr(settings, "report_run_timeout", 900)
    monkeypatch.setattr(
        settings,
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
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    user_id = uuid.uuid4()
    request = build_turn_request(db, make_turn_spec(user_id=user_id))
    assert request.user_id == str(user_id)


def test_build_turn_request_project_always_present(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every session lives in a project, so the block is never absent."""
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec())
    assert request.project is not None


def test_build_turn_request_project_maps_fields(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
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
        "workflow_model": "pypsa-eur",
        "profiled": True,
        "workdir": "/data/projects/x",
        # No db row to read the specs from, so the stage is the first one
        # and the workflow reads absent; nor a landing state.
        "stage": "scoping",
        "workflow_status": "absent",
        "workflow_error": None,
        "networks": [],
        "specs": None,
        "live_run_id": None,
    }


def test_build_turn_request_networks_lists_every_record_and_flags_missing(
    db: Session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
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
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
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
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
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
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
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
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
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
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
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
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    seed_agent_models(db, "default-model", "other-model")
    stub_models_fetch(monkeypatch)  # no payload -> every fetch fails

    request = build_turn_request(db, make_turn_spec(model="other-model"))

    assert request.roles["chat"].model == "other-model"


def test_build_turn_request_roles_carry_only_chat_without_a_decision_model(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)

    request = build_turn_request(db, make_turn_spec())

    assert list(request.roles) == ["chat"]
    assert request.roles["chat"].kind == "chat"
    # No title role is assigned, so titling reuses the chat block.
    assert role_config(request.roles, "title") == request.roles["chat"]


def test_build_turn_request_roles_add_the_decision_model_on_the_connection(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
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


def test_build_turn_request_instructions_none_by_default(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec())
    assert request.instructions is None


def test_build_turn_request_instructions_forwarded(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    spec = make_turn_spec(instructions="Answer in French.")
    request = build_turn_request(db, spec)
    assert request.instructions == "Answer in French."


def test_build_turn_request_knowledge_root(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec())
    assert request.knowledge.root == str(settings.knowledge_path)


def test_build_turn_request_monitors_default_is_empty(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec())
    assert request.monitors.model_dump() == {"armed": [], "notes": []}


def test_build_turn_request_monitors_forwarded(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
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
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    _ready_model(db, monkeypatch)
    message_id = uuid.uuid4()
    request = build_turn_request(db, make_turn_spec(message_id=message_id))
    assert request.message_id == str(message_id)


def test_turn_request_requires_message_id() -> None:
    """The wire schema rejects a payload with no message id, no default."""
    from pydantic import ValidationError

    from agent_contract.schemas import TurnRequest

    payload = {
        "session_id": "s1",
        "prompt": "hi",
        "roles": {"chat": {"model": "m", "base_url": "http://model"}},
        "app": {"base_url": "http://app", "turn_token": "tok"},
    }
    with pytest.raises(ValidationError):
        TurnRequest.model_validate(payload)


def test_build_turn_request_passes_the_session_project(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    test_user, session, _msg = seed_streaming_message(db)
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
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

    request = build_turn_request(
        db,
        make_turn_spec(
            session_id=session.id,
            user_id=test_user.id,
            project_id=project.id,
            workflow_url=project.workflow_url,
            workdir=project_dir(project),
        ),
    )

    assert request.project.model_dump() == {
        "project_id": str(project.id),
        "workflow_url": "https://github.com/PyPSA/pypsa-eur",
        "workflow_model": "pypsa-eur",
        "profiled": True,
        "workdir": str(project_dir(project)),
        "stage": "scoping",
        "workflow_status": "absent",
        "workflow_error": None,
        "networks": [],
        "specs": None,
        "live_run_id": None,
    }


def test_build_turn_request_carries_the_timeout(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(settings, "agent_turn_timeout", 123)
    _ready_model(db, monkeypatch)
    assert build_turn_request(db, make_turn_spec()).timeout == 123.0


def test_build_turn_request_carries_the_session_skills(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(settings, "mode", "local")
    monkeypatch.setenv("PYPSA_APP_LOCAL_APP_URL", "http://127.0.0.1:9000")
    _ready_model(db, monkeypatch)
    request = build_turn_request(db, make_turn_spec(skills=("study",)))

    assert request.skills == ["study"]


def test_open_spec_reads_the_session_skills(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(settings, "mode", "local")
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
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(settings, "mode", "local")
    monkeypatch.setenv("PYPSA_APP_LOCAL_APP_URL", "http://127.0.0.1:9000")
    _ready_model(db, monkeypatch)
    assert build_turn_request(db, make_turn_spec()).skills == []


def test_jev_timeout_leaves_headroom_inside_the_title_budget() -> None:
    from agent.decide import JEV_TIMEOUT_SECONDS
    from agent.jobs import TITLE_TIMEOUT

    assert JEV_TIMEOUT_SECONDS < TITLE_TIMEOUT / 2
