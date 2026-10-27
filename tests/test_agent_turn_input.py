"""`build_turn_input`: the turn's input assembled from its message row.

Covers the model and role blocks, the project, exec, backend and
knowledge fields, and the skills a session carries.
"""

import uuid

import pypsa
import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentMessage,
    AgentModel,
    AgentSession,
    BackendType,
    ComputeBackendRow,
    MessageStatus,
    MonitorKind,
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.schemas.turn import role_config
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent import llm
from pypsa_app.backend.services.agent.monitors import arm_monitor
from pypsa_app.backend.services.agent.turn_input import (
    TurnInput,
    build_turn_input,
    project_networks_payload,
)
from pypsa_app.backend.services.agent.turn_open import open_spec
from pypsa_app.backend.services.projects.workflow import default_workflow_url
from pypsa_app.backend.settings import API_V1_PREFIX, settings
from pypsa_app.backend.workdir.paths import project_dir
from tests.helpers.agent import seed_turn
from tests.helpers.agent_llm import seed_agent_models, stub_models_fetch
from tests.helpers.networks import add_network
from tests.helpers.users import admin_user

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


def _build(db: Session, message: AgentMessage) -> TurnInput:
    """`build_turn_input` with the networks the caller scans beforehand."""
    return build_turn_input(
        db, message, project_networks_payload(message.session.project)
    )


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


def test_build_turn_input_local_mode_follows_the_deployment_mode(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mode", "local")
    _ready_model(db, monkeypatch)
    assert _build(db, seed_turn(db)).local_mode is True


def test_build_turn_input_exec_absent_when_disabled(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Server mode leaves exec off unless explicitly enabled.
    monkeypatch.setattr(settings, "mode", "server")
    _ready_model(db, monkeypatch)
    request = _build(db, seed_turn(db))
    assert request.exec is None


def test_build_turn_input_exec_present_when_enabled(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    request = _build(db, seed_turn(db))
    assert request.exec.model_dump() == {
        "python": "/usr/bin/python3",
        "timeout": 120,
        "output_cap": 32768,
        "default_repo_url": default_workflow_url(),
        "dryrun_timeout": 300,
        "report_run_timeout": 900,
    }
    assert request.exec.default_repo_url == "https://github.com/PyPSA/pypsa-eur"


def test_build_turn_input_carries_the_user_id(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db, monkeypatch)
    user = add_user(db)
    turn = _build(db, seed_turn(db, user=user))
    assert turn.user_id == user.id


def test_build_turn_input_project_always_present(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every session lives in a project, so the block is never absent."""
    _ready_model(db, monkeypatch)
    request = _build(db, seed_turn(db))
    assert request.project is not None


def test_build_turn_input_project_maps_fields(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db, monkeypatch)
    message = seed_turn(db, workflow_url="https://github.com/PyPSA/pypsa-eur")
    session = db.get(AgentSession, message.session_id)
    turn = _build(db, message)
    assert turn.project.model_dump() == {
        "project_id": str(session.project_id),
        "workflow_url": "https://github.com/PyPSA/pypsa-eur",
        "workflow_model": "pypsa-eur",
        "profiled": True,
        "workdir": str(project_dir(session.project)),
        "networks": [],
        "live_run_id": None,
        "stage": "scoping",
    }


def test_build_turn_input_networks_lists_ready_records_keyed_by_path(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = Project(name="p")
    db.add(project)
    db.commit()
    path = add_network(project, name="Present")
    # A source file whose record does not exist yet is converting, so unlisted.
    pending = pypsa.Network()
    pending.add("Bus", "b")
    pending.export_to_netcdf(project_dir(project) / "pending.nc")
    _ready_model(db, monkeypatch)

    request = _build(db, seed_turn(db, project=project))

    assert [n.model_dump() for n in request.project.networks] == [
        {
            "path": path,
            "name": "Present",
            "record_path": str(project_dir(project) / path),
        }
    ]


def _add_backend_row(
    db: Session, name: str, type_: BackendType = BackendType.SLURM_SSH
) -> ComputeBackendRow:
    backend = ComputeBackendRow(name=name, type=type_, is_active=True)
    db.add(backend)
    db.commit()
    return backend


def test_build_turn_input_backends_flag_the_local_sentinel_default(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db, monkeypatch)
    admin = admin_user(db)
    _add_backend_row(db, "local", BackendType.LOCAL)
    _add_backend_row(db, "zecm")

    request = _build(db, seed_turn(db, user=admin))

    assert [b.model_dump() for b in request.backends] == [
        {"name": "local", "type": "local", "default": True},
        {"name": "zecm", "type": "slurm-ssh", "default": False},
    ]


def test_build_turn_input_backends_omit_one_allowlisted_to_someone_else(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db, monkeypatch)
    member = add_user(db)
    other = add_user(db)
    _add_backend_row(db, "local", BackendType.LOCAL)
    restricted = _add_backend_row(db, "zecm")
    restricted.allowlist_users.append(other)
    db.commit()

    request = _build(db, seed_turn(db, user=member))

    assert [b.name for b in request.backends] == ["local"]


def test_build_turn_input_backends_without_a_sentinel_flag_none(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db, monkeypatch)
    admin = admin_user(db)
    _add_backend_row(db, "one")
    _add_backend_row(db, "two")

    request = _build(db, seed_turn(db, user=admin))

    assert [b.name for b in request.backends] == ["one", "two"]
    assert not any(b.default for b in request.backends)


def test_build_turn_input_model_resolution(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db, monkeypatch, "default-model", "other-model")
    assert _build(db, seed_turn(db, model=None)).roles["chat"].model == "default-model"
    assert (
        _build(db, seed_turn(db, model="other-model")).roles["chat"].model
        == "other-model"
    )
    # A model removed from the allowlist degrades to the default.
    stale = _build(db, seed_turn(db, model="retired-model"))
    assert stale.roles["chat"].model == "default-model"


def test_build_turn_input_model_resolves_an_enabled_but_unlisted_model(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session model with a curated, enabled row the endpoint's `/models`
    does not list still resolves, since the curated table is the allowlist
    (a proxy may serve models it does not list)."""
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    seed_agent_models(db, "default-model", "other-model")
    # The endpoint does not list "other-model", though its row is enabled.
    stub_models_fetch(monkeypatch, {"data": [{"id": "default-model"}]})

    request = _build(db, seed_turn(db, model="other-model"))

    assert request.roles["chat"].model == "other-model"


def test_build_turn_input_model_resolves_a_curated_model_when_the_fetch_fails(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed `/models` fetch must not empty the allowlist a turn already
    trusts, the session's curated, non-default model still resolves."""
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    seed_agent_models(db, "default-model", "other-model")
    stub_models_fetch(monkeypatch)  # no payload -> every fetch fails

    request = _build(db, seed_turn(db, model="other-model"))

    assert request.roles["chat"].model == "other-model"


def test_build_turn_input_roles_carry_only_chat_without_a_decision_model(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db, monkeypatch)

    request = _build(db, seed_turn(db))

    assert list(request.roles) == ["chat"]
    assert request.roles["chat"].kind == "chat"
    # No title role is assigned, so titling reuses the chat block.
    assert role_config(request.roles, "title") == request.roles["chat"]


def _decision_role(db: Session, monkeypatch: pytest.MonkeyPatch, **saved: str):
    """The decision role of a seeded turn after saving the given settings keys."""
    _ready_model(db, monkeypatch)
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_MODEL, "jev/decide")
    for key, value in saved.items():
        runtime_settings.set_value(db, getattr(runtime_settings, key), value)
    return _build(db, seed_turn(db)).roles["decision"]


def test_build_turn_input_decision_role_defaults_to_the_decisions_url(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    decision = _decision_role(db, monkeypatch)

    assert decision.kind == "decision"
    assert decision.model == "jev/decide"
    assert decision.base_url == settings.agent_decision_url
    assert decision.base_url == "https://openrouter.ai/api/alpha/decisions"


def test_build_turn_input_decision_role_reuses_the_chat_key_on_the_chat_host(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    decision = _decision_role(
        db,
        monkeypatch,
        KEY_BASE_URL="http://a/v1",
        KEY_DECISION_URL="http://a/alpha/decisions",
    )

    assert decision.base_url == "http://a/alpha/decisions"
    assert decision.api_key == "sk-test"


def test_build_turn_input_decision_role_has_no_key_on_another_host(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    decision = _decision_role(
        db,
        monkeypatch,
        KEY_BASE_URL="http://a/v1",
        KEY_DECISION_URL="http://b/alpha/decisions",
    )

    assert decision.api_key is None


def test_build_turn_input_decision_role_prefers_its_own_key(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    decision = _decision_role(
        db,
        monkeypatch,
        KEY_BASE_URL="http://a/v1",
        KEY_DECISION_URL="http://b/alpha/decisions",
        KEY_DECISION_API_KEY="sk-decide",
    )

    assert decision.api_key == "sk-decide"


def test_build_turn_input_roles_drop_decision_for_an_empty_model(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db, monkeypatch)
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_MODEL, "")

    request = _build(db, seed_turn(db))

    assert list(request.roles) == ["chat"]
    assert role_config(request.roles, "decision") == request.roles["chat"]


def test_save_connection_keeps_the_decision_model_on_a_chat_base_url_change(
    db: Session,
) -> None:
    runtime_settings.set_value(db, runtime_settings.KEY_BASE_URL, "http://a/v1")
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_MODEL, "jev/decide")

    llm.save_connection(db, {"api_key": "k"})
    llm.save_connection(db, {"base_url": "http://b/v1"})

    assert llm.decision_model(db) == "jev/decide"


def test_save_connection_clears_the_decision_model_on_a_decision_url_change(
    db: Session,
) -> None:
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_URL, "http://a/d")
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_MODEL, "jev/decide")

    llm.save_connection(db, {"decision_api_key": "k"})
    assert llm.decision_model(db) == "jev/decide"

    llm.save_connection(db, {"decision_url": "http://b/d"})
    assert llm.decision_model(db) is None


def test_save_connection_strips_the_decision_model(db: Session) -> None:
    llm.save_connection(db, {"decision_model": "  jev/decide \n"})
    assert llm.decision_model(db) == "jev/decide"


def test_build_turn_input_instructions_none_by_default(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db, monkeypatch)
    request = _build(db, seed_turn(db))
    assert request.instructions is None


def test_build_turn_input_instructions_forwarded(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db, monkeypatch)
    request = _build(db, seed_turn(db, instructions="Answer in French."))
    assert request.instructions == "Answer in French."


def test_build_turn_input_knowledge_root(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db, monkeypatch)
    request = _build(db, seed_turn(db))
    assert request.knowledge.root == str(settings.knowledge_path)


def test_build_turn_input_monitors_default_is_empty(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db, monkeypatch)
    request = _build(db, seed_turn(db))
    assert request.monitors.model_dump() == {"armed": [], "notes": []}


def test_build_turn_input_monitors_carry_the_armed_ones(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db, monkeypatch)
    message = seed_turn(db)
    session = db.get(AgentSession, message.session_id)
    subject_id = uuid.uuid4()
    monitor = arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=subject_id,
        name="n",
        message="watching",
    )

    turn = _build(db, message)

    (armed,) = turn.monitors.armed
    assert (armed.id, armed.kind, armed.subject_id, armed.name) == (
        str(monitor.id),
        "run",
        str(subject_id),
        "n",
    )
    assert turn.monitors.notes == []


def test_build_turn_input_carries_message_id(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db, monkeypatch)
    message = seed_turn(db)
    assert _build(db, message).message_id == message.id


def test_build_turn_input_passes_the_session_project(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    test_user = add_user(db)
    _ready_model(db, monkeypatch)
    project = Project(
        name="p",
        workflow_url="https://github.com/PyPSA/pypsa-eur",
    )
    project.members.append(ProjectMember(user_id=test_user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()

    turn = _build(db, seed_turn(db, user=test_user, project=project))

    assert turn.project.model_dump() == {
        "project_id": str(project.id),
        "workflow_url": "https://github.com/PyPSA/pypsa-eur",
        "workflow_model": "pypsa-eur",
        "profiled": True,
        "workdir": str(project_dir(project)),
        "networks": [],
        "live_run_id": None,
        "stage": "scoping",
    }


def test_build_turn_input_carries_the_timeout(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_turn_timeout", 123)
    _ready_model(db, monkeypatch)
    assert _build(db, seed_turn(db)).timeout == 123.0


def test_build_turn_input_carries_the_session_skills(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mode", "local")
    _ready_model(db, monkeypatch)
    message = seed_turn(db, skills=["study"])

    assert _build(db, message).skills == ("study",)


def test_open_spec_leaves_the_session_skills_for_the_input(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db, monkeypatch)
    _, session, msg = seed_streaming_message(db)
    msg.status = MessageStatus.COMPLETE
    session.skills = ["study"]
    db.commit()
    message_id = uuid.uuid4()

    open_spec(
        db,
        session,
        AgentMessage(
            session_id=session.id,
            role="user",
            parts={},
            status=MessageStatus.COMPLETE,
        ),
        message_id=message_id,
    )
    db.commit()

    opened = db.get(AgentMessage, message_id)
    assert opened is not None
    assert _build(db, opened).skills == ("study",)


def test_build_turn_input_defaults_to_no_skills(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mode", "local")
    _ready_model(db, monkeypatch)
    assert _build(db, seed_turn(db)).skills == ()


def test_decision_timeout_leaves_headroom_inside_the_title_budget() -> None:
    from pypsa_app.backend.agent.decide import DECISION_TIMEOUT_SECONDS
    from pypsa_app.backend.agent.turn_job import TITLE_TIMEOUT

    assert DECISION_TIMEOUT_SECONDS < TITLE_TIMEOUT / 2
