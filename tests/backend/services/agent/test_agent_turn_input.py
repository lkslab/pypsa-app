"""`build_turn_input`: the turn's input assembled from its message row.

Covers the model and role blocks, the project, exec, backend and
knowledge fields, and the skills a session carries.
"""

import sys
import uuid

import pypsa
import pytest
from sqlalchemy.orm import Session

from knowledge import Policy, registry_root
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
    utcnow,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent.monitors import arm_monitor
from pypsa_app.backend.services.agent.turn_input import (
    TurnInput,
    build_turn_input,
)
from pypsa_app.backend.services.agent.turn_open import open_spec
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workflows.selection import default_workflow_url
from tests.support.agent import networks_payload, seed_turn
from tests.support.agent_llm import seed_agent_models
from tests.support.knowledge import (
    FIXTURE_TREE,
    fixture_knowledge,
)
from tests.support.networks import add_network
from tests.support.settings import settings_override
from tests.support.study import GOOD_SPECS, settle_all, study_for
from tests.support.users import admin_user

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Local mode, which has no postgres leg."""
    return {"mode": "local"}


def _build(db: Session, message: AgentMessage) -> TurnInput:
    """`build_turn_input` with the networks the caller scans beforehand."""
    return build_turn_input(db, message, networks_payload(db, message.session.project))


def _land_checkout(db: Session, project: Project) -> None:
    """Give a provisioned project the checkout and sha a landed clone leaves."""
    git_dir = project_dir(project) / ".git"
    git_dir.mkdir(parents=True)
    (git_dir / "HEAD").write_text("ref: refs/heads/main\n")
    project.workflow_sha = "0" * 40
    db.commit()


def _ready_model(db: Session, *ids: str) -> None:
    """Resolve a connection and curate `ids` (one placeholder model by default) as the
    allowlist, so the model block resolves instead of raising 503.

    A no-op past the first call per db.
    """
    resolved = ids or ("default-model",)
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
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


def test_build_turn_input_local_mode_follows_the_deployment_mode(db: Session) -> None:
    settings_override(mode="local")
    _ready_model(db)
    assert _build(db, seed_turn(db)).local_mode is True


def test_build_turn_input_exec_absent_when_disabled(db: Session) -> None:
    # Server mode leaves exec off unless explicitly enabled.
    settings_override(mode="server")
    _ready_model(db)
    request = _build(db, seed_turn(db))
    assert request.exec is None


def test_build_turn_input_exec_present_when_enabled(db: Session) -> None:
    # Server mode with an explicit exec runtime turns exec on.
    settings_override(
        mode="server",
        exec_runtime="unsafe-process",
        agent_exec_python="/usr/bin/python3",
        agent_exec_timeout=120,
        agent_exec_output_cap=32768,
        agent_dryrun_timeout=300,
        report_run_timeout=900,
    )
    _ready_model(db)
    request = _build(db, seed_turn(db))
    assert request.exec.model_dump() == {
        "python": "/usr/bin/python3",
        "timeout": 120,
        "output_cap": 32768,
        "default_repo_url": default_workflow_url(),
        "dryrun_timeout": 300,
        "report_run_timeout": 900,
    }
    assert request.exec.default_repo_url == default_workflow_url()


def test_build_turn_input_carries_the_user_id(db: Session) -> None:
    _ready_model(db)
    user = add_user(db)
    turn = _build(db, seed_turn(db, user=user))
    assert turn.user_id == user.id


def test_build_turn_input_project_always_present(db: Session) -> None:
    """Every session lives in a project, so the block is never absent."""
    _ready_model(db)
    request = _build(db, seed_turn(db))
    assert request.project is not None


def test_build_turn_input_project_maps_fields(db: Session) -> None:
    _ready_model(db)
    message = seed_turn(
        db, workflow_url="https://github.com/PyPSA/pypsa-eur", model_id="pypsa-eur"
    )
    session = db.get(AgentSession, message.session_id)
    _land_checkout(db, session.project)
    turn = _build(db, message)
    assert turn.project.model_dump() == {
        "project_id": str(session.project_id),
        "workflow_url": "https://github.com/PyPSA/pypsa-eur",
        "model_id": "pypsa-eur",
        "workdir": str(project_dir(session.project)),
        "networks": [],
        "stage": "scoping",
        "specs_block": None,
    }


def test_build_turn_input_project_has_no_workflow_before_the_checkout_lands(
    db: Session,
) -> None:
    """A clone enqueued or failed leaves `workflow_url` set with no checkout."""
    _ready_model(db)
    message = seed_turn(db, workflow_url="https://github.com/PyPSA/pypsa-eur")

    turn = _build(db, message)

    assert turn.project.workflow_url is None
    assert turn.project.model_id is None


def test_build_turn_input_specs_block_follows_the_bound_model_mid_clone(
    db: Session,
) -> None:
    """The profile resolves from the project model, set before the clone lands."""
    _ready_model(db)
    message = seed_turn(
        db, workflow_url="https://github.com/PyPSA/pypsa-eur", model_id="pypsa-eur"
    )
    session = db.get(AgentSession, message.session_id)
    settle_all(db, study_for(db, session), GOOD_SPECS)

    turn = _build(db, message)

    assert turn.project.workflow_url is None
    assert turn.project.specs_block is not None
    assert "[config: " in turn.project.specs_block


def test_build_turn_input_carries_the_stage_and_specs_block_of_the_open_study(
    db: Session,
) -> None:
    _ready_model(db)
    message = seed_turn(db, workflow_url="https://github.com/PyPSA/pypsa-eur")
    session = db.get(AgentSession, message.session_id)
    settle_all(db, study_for(db, session), GOOD_SPECS)

    turn = _build(db, message)

    assert turn.project.stage == "pre-bundle"
    block = turn.project.specs_block
    assert block is not None
    assert "question (" in block
    assert "Settled:\nquestion: What is the cheapest way" in block
    assert "foresight: overnight -- single-year is the default" in block


def test_build_turn_input_has_no_specs_block_once_the_study_is_closed(
    db: Session,
) -> None:
    _ready_model(db)
    message = seed_turn(db, workflow_url="https://github.com/PyPSA/pypsa-eur")
    session = db.get(AgentSession, message.session_id)
    study = settle_all(db, study_for(db, session), GOOD_SPECS)
    study.closed_at = utcnow()
    db.commit()

    turn = _build(db, message)

    assert turn.project.stage == "scoping"
    assert turn.project.specs_block is None


def test_build_turn_input_networks_lists_ready_records_keyed_by_path(
    db: Session,
) -> None:
    project = Project(name="p")
    db.add(project)
    db.commit()
    path = add_network(project, name="Present")
    # A source file whose record does not exist yet is converting, so unlisted.
    pending = pypsa.Network()
    pending.add("Bus", "b")
    pending.export_to_netcdf(project_dir(project) / "pending.nc")
    _ready_model(db)

    request = _build(db, seed_turn(db, project=project))

    assert [n.model_dump() for n in request.project.networks] == [
        {"path": path, "name": "Present"}
    ]


def _add_backend_row(
    db: Session, name: str, type_: BackendType = BackendType.SLURM_SSH
) -> ComputeBackendRow:
    backend = ComputeBackendRow(name=name, type=type_, is_active=True)
    db.add(backend)
    db.commit()
    return backend


def test_build_turn_input_backends_flag_the_local_sentinel_default(db: Session) -> None:
    _ready_model(db)
    admin = admin_user(db)
    _add_backend_row(db, "local", BackendType.LOCAL)
    _add_backend_row(db, "zecm")

    request = _build(db, seed_turn(db, user=admin))

    assert [b.model_dump() for b in request.backends] == [
        {"name": "local", "type": "local", "default": True},
        {"name": "zecm", "type": "slurm-ssh", "default": False},
    ]


def test_build_turn_input_backends_omit_one_allowlisted_to_someone_else(
    db: Session,
) -> None:
    _ready_model(db)
    member = add_user(db)
    other = add_user(db)
    _add_backend_row(db, "local", BackendType.LOCAL)
    restricted = _add_backend_row(db, "zecm")
    restricted.allowlist_users.append(other)
    db.commit()

    request = _build(db, seed_turn(db, user=member))

    assert [b.name for b in request.backends] == ["local"]


def test_build_turn_input_backends_without_a_sentinel_flag_none(db: Session) -> None:
    _ready_model(db)
    admin = admin_user(db)
    _add_backend_row(db, "one")
    _add_backend_row(db, "two")

    request = _build(db, seed_turn(db, user=admin))

    assert [b.name for b in request.backends] == ["one", "two"]
    assert not any(b.default for b in request.backends)


def test_build_turn_input_model_resolution(db: Session) -> None:
    _ready_model(db, "default-model", "other-model")
    assert _build(db, seed_turn(db, model=None)).model.model == "default-model"
    assert _build(db, seed_turn(db, model="other-model")).model.model == "other-model"
    # A model removed from the allowlist degrades to the default.
    stale = _build(db, seed_turn(db, model="retired-model"))
    assert stale.model.model == "default-model"


def test_build_turn_input_model_resolves_an_enabled_but_unlisted_model(
    db: Session,
) -> None:
    """A session model with a curated, enabled row the endpoint's `/models`
    does not list still resolves, since the curated table is the allowlist
    (a proxy may serve models it does not list)."""
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    seed_agent_models(db, "default-model", "other-model")

    request = _build(db, seed_turn(db, model="other-model"))

    assert request.model.model == "other-model"


def test_build_turn_input_knowledge_root(db: Session) -> None:
    _ready_model(db)
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")
    request = _build(db, seed_turn(db, model_id="alpha"))
    assert request.knowledge == fixture_knowledge()


def test_build_turn_input_knowledge_is_general_only_without_a_model(
    db: Session,
) -> None:
    _ready_model(db)
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")
    request = _build(db, seed_turn(db))
    assert request.knowledge is not None
    assert request.knowledge.model is None
    assert request.knowledge.pin is None


def test_build_turn_input_policy_is_the_registry_root(db: Session) -> None:
    pytest.importorskip("policy_registry")
    _ready_model(db)
    assert _build(db, seed_turn(db)).policy == Policy.open(registry_root())


def test_build_turn_input_without_the_registry_has_no_policy(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db)
    monkeypatch.setitem(sys.modules, "policy_registry", None)
    assert _build(db, seed_turn(db)).policy is None


def test_build_turn_input_monitors_default_is_empty(db: Session) -> None:
    _ready_model(db)
    request = _build(db, seed_turn(db))
    assert request.monitors.model_dump() == {"armed": [], "notes": []}


def test_build_turn_input_monitors_carry_the_armed_ones(db: Session) -> None:
    _ready_model(db)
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


def test_build_turn_input_carries_message_id(db: Session) -> None:
    _ready_model(db)
    message = seed_turn(db)
    assert _build(db, message).message_id == message.id


def test_build_turn_input_passes_the_session_project(db: Session) -> None:
    test_user = add_user(db)
    _ready_model(db)
    project = Project(
        name="p",
        workflow_url="https://github.com/PyPSA/pypsa-eur",
        model_id="pypsa-eur",
    )
    project.members.append(ProjectMember(user_id=test_user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()

    _land_checkout(db, project)

    turn = _build(db, seed_turn(db, user=test_user, project=project))

    assert turn.project.model_dump() == {
        "project_id": str(project.id),
        "workflow_url": "https://github.com/PyPSA/pypsa-eur",
        "model_id": "pypsa-eur",
        "workdir": str(project_dir(project)),
        "networks": [],
        "stage": "scoping",
        "specs_block": None,
    }


def test_build_turn_input_carries_the_timeout(db: Session) -> None:
    settings_override(mode="server", agent_turn_timeout=123)
    _ready_model(db)
    assert _build(db, seed_turn(db)).timeout == 123.0


def test_build_turn_input_carries_the_session_skills(db: Session) -> None:
    settings_override(mode="local")
    _ready_model(db)
    message = seed_turn(db, skills=["study"])

    assert _build(db, message).skills == ("study",)


def test_open_spec_leaves_the_session_skills_for_the_input(db: Session) -> None:
    _ready_model(db)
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


def test_build_turn_input_defaults_to_no_skills(db: Session) -> None:
    settings_override(mode="local")
    _ready_model(db)
    assert _build(db, seed_turn(db)).skills == ()
