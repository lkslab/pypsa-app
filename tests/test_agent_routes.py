"""Agent route authorization and back-channel behavior."""

import json
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import Mock

import httpx
import pypsa
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session, object_session

from agent_contract.errors import ErrorCode
from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.api.routes.agent.backchannel import (
    workflow as agent_workflow_module,
)
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.api.routes.version import router as version_router
from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.kernel.workdir import (
    create_session_dir,
    project_dir,
    project_figure_dir,
    read_report_file,
    session_dir,
)
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    BackendType,
    ComputeBackendRow,
    MonitorKind,
    MonitorState,
    Network,
    Project,
    ProjectMember,
    ProjectRole,
    Report,
    Run,
    RunJob,
    RunJobStatus,
    RunStatus,
    TaskOwner,
    TitleSource,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.schemas.agent import AgentSessionResponse, MonitorResponse
from pypsa_app.backend.schemas.task import TaskQueuedResponse
from pypsa_app.backend.services.agent import llm
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent.artifacts import (
    ArtifactNotFoundError,
    ensure_specs,
    peek_artifact,
    write_artifact,
)
from pypsa_app.backend.services.agent.turn_open import open_spec
from pypsa_app.backend.services.figures.bundles import (
    read_bundle,
)
from pypsa_app.backend.services.projects.workflow import (
    WORKFLOW_CLONE_TAG,
    default_workflow_url,
    project_tag,
)
from pypsa_app.backend.services.reports.report import create_report
from pypsa_app.backend.services.runs import backend_registry as backend_registry_module
from pypsa_app.backend.services.runs import control, storage
from pypsa_app.backend.services.runs.compute import CollectResult
from pypsa_app.backend.services.runs.failures import STATUS_TRACEBACK_MAX_CHARS
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.tasks import flows as flows_module
from pypsa_app.backend.tasks import run_flow
from pypsa_app.backend.utils.agent_token import mint_turn_token
from pypsa_app.backend.workflow_catalog import CATALOG
from runner.models import JobStatusResponse, TailResponse
from tests.helpers.agent_llm import seed_agent_models, stub_models_fetch
from tests.helpers.compute import FakeComputeBackend
from tests.helpers.flows import local_git_origin
from tests.helpers.git import mark_checkout
from tests.helpers.networks import add_network, clashing_network_file
from tests.helpers.prompts import LANDING_HEADING, STATE_EMPTY
from tests.helpers.users import add_member, authenticate_as

if TYPE_CHECKING:
    from pypsa_app.backend.services.agent.turn_spec import TurnSpec

pytestmark = pytest.mark.prefect

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


@pytest.fixture(autouse=True)
def _isolate_discovery(monkeypatch: pytest.MonkeyPatch):
    """Empty the discovery cache each side of a test and default the fetch to
    a single fetched id, auto-bootstrapped as the default the moment anything
    reads capability. The `app` fixture's `agent_llm_api_key` resolves a
    connection for every test here, so this keeps the assistant `ready` by
    default the way the old env model list did. A test that cares about a
    specific curated set overrides the stub itself."""
    llm._discovery_cache.clear()
    stub_models_fetch(monkeypatch, {"data": [{"id": "default-model"}]})
    yield
    llm._discovery_cache.clear()


@pytest.fixture(autouse=True)
def _stub_backend_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_add_backend` registers a real row through the live registry so
    dispatch and allowlist logic run for real. No test in this file drives
    a registered row's own compute adapter (that contract lives in
    `test_compute_contract.py`), so every row here resolves to a cheap stub
    instead of one that would need a declared backends file entry.
    """
    monkeypatch.setattr(
        backend_registry_module,
        "compute_backend_for",
        lambda _row: FakeComputeBackend(),
    )


@pytest.fixture
def app(app_factory) -> FastAPI:
    """The agent and version routers mounted at their production prefixes,
    with the agent settings the token helpers (module singleton) need.
    """
    return app_factory(
        (agent_router, AGENT_PREFIX),
        (version_router, f"{API_V1_PREFIX}/version"),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        agent_llm_api_key="sk-test",
    )


@pytest.fixture
def agent_client(app: FastAPI) -> TestClient:
    return TestClient(app)


def add_user(
    db: Session,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=status)
    db.add(user)
    db.commit()
    return user


@pytest.fixture
def other_user_client(app: FastAPI, db: Session) -> TestClient:
    """A second client authenticated as a different user, same database.

    A fresh app rather than swapping the shared app's override in place,
    since the two clients need to act as distinct users in the same test.
    """
    stranger = add_user(db)

    async def _override() -> User | None:
        with new_session() as session:
            return session.get(User, stranger.id)

    other_app = FastAPI()
    install_exception_handlers(other_app)
    other_app.include_router(agent_router, prefix=AGENT_PREFIX)
    other_app.dependency_overrides[get_current_user_optional] = _override
    # Shares the primary app's turn registry: a live buffer is process-global
    # by design (keyed only by message id), and these two apps stand in for
    # two requests hitting the same process.
    other_app.state.turns = app.state.turns
    return TestClient(other_app)


def test_backchannel_rejects_bad_token(agent_client: TestClient) -> None:
    r = agent_client.post(
        f"{AGENT_PREFIX}/reports",
        json={"markdown": "## A\nx"},
        headers={"Authorization": "Bearer garbage"},
    )
    assert r.status_code == 401


def _create_report(agent_client: TestClient, token: str) -> dict:
    r = agent_client.post(
        f"{AGENT_PREFIX}/reports",
        json={"markdown": "## Findings\nWind dominates."},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_backchannel_creates_report(agent_client: TestClient, db: Session) -> None:
    """A report written through the back channel lands in the session's project."""
    test_user = add_user(db)
    project = _add_project(db, test_user)
    body = _create_report(agent_client, _mint_turn(db, test_user, project))
    report = db.get(Report, uuid.UUID(body["report_id"]))
    assert report is not None
    assert report.project_id == project.id
    assert read_report_file(project, report.id) == "## Findings\nWind dominates."
    assert body["ref"] == f':report{{id="{report.id}"}}'


def test_backchannel_report_joins_the_sessions_project(
    agent_client: TestClient, db: Session
) -> None:
    """A report the agent writes belongs where the chat that asked for it does."""
    test_user = add_user(db)
    project = _add_project(db, test_user)
    body = _create_report(agent_client, _mint_turn(db, test_user, project))
    report = db.get(Report, uuid.UUID(body["report_id"]))
    assert report is not None
    assert report.project_id == project.id


def test_backchannel_report_saved_twice_updates_the_same_report(
    agent_client: TestClient, db: Session
) -> None:
    """One report per session: calling the back channel twice with the
    current token updates the same row instead of creating a second one."""
    test_user = add_user(db)
    project = _add_project(db, test_user)
    token = _mint_turn(db, test_user, project)

    first = agent_client.post(
        f"{AGENT_PREFIX}/reports",
        json={"markdown": "## A\nfirst"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert first.status_code == 201, first.text
    current = agent_client.get(
        f"{AGENT_PREFIX}/reports", headers={"Authorization": f"Bearer {token}"}
    ).json()

    second = agent_client.post(
        f"{AGENT_PREFIX}/reports",
        json={
            "markdown": "## A\nsecond",
            "updated_at": current["updated_at"],
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert second.status_code == 201, second.text

    assert second.json()["report_id"] == first.json()["report_id"]
    assert second.json()["name"] == "Findings"
    report = db.get(Report, uuid.UUID(second.json()["report_id"]))
    assert report is not None
    assert read_report_file(project, report.id) == "## A\nsecond"


def test_backchannel_gets_the_bound_report(
    agent_client: TestClient, db: Session
) -> None:
    """GET returns the session's bound report's markdown and its
    concurrency token."""
    test_user = add_user(db)
    project = _add_project(db, test_user)
    token = _mint_turn(db, test_user, project)
    created = _create_report(agent_client, token)

    r = agent_client.get(
        f"{AGENT_PREFIX}/reports", headers={"Authorization": f"Bearer {token}"}
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["report_id"] == created["report_id"]
    assert body["name"] == created["name"]
    assert body["markdown"] == "## Findings\nWind dominates."
    assert body["updated_at"] is not None


def test_backchannel_get_report_404_without_one(
    agent_client: TestClient, db: Session
) -> None:
    test_user = add_user(db)
    project = _add_project(db, test_user)
    token = _mint_turn(db, test_user, project)

    r = agent_client.get(
        f"{AGENT_PREFIX}/reports", headers={"Authorization": f"Bearer {token}"}
    )

    assert r.status_code == 404
    assert r.json()["detail"] == "No report yet"


def test_backchannel_save_returns_a_token_the_next_save_accepts(
    agent_client: TestClient, db: Session
) -> None:
    """The save receipt carries the new token, so a second save needs no GET."""
    test_user = add_user(db)
    project = _add_project(db, test_user)
    token = _mint_turn(db, test_user, project)
    created = _create_report(agent_client, token)

    r = agent_client.post(
        f"{AGENT_PREFIX}/reports",
        json={"markdown": "## A\nupdated", "updated_at": created["updated_at"]},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 201, r.text
    assert r.json()["name"] == "Findings"
    assert r.json()["updated_at"] != created["updated_at"]
    assert read_report_file(project, uuid.UUID(created["report_id"])) == "## A\nupdated"


def test_backchannel_save_report_with_a_stale_token_is_409(
    agent_client: TestClient, db: Session
) -> None:
    """A stale token 409s with the current report, and never touches the file."""
    test_user = add_user(db)
    project = _add_project(db, test_user)
    token = _mint_turn(db, test_user, project)
    created = _create_report(agent_client, token)
    report_id = uuid.UUID(created["report_id"])

    r = agent_client.post(
        f"{AGENT_PREFIX}/reports",
        json={"markdown": "## A\nclobber", "updated_at": "2000-01-01T00:00:00Z"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 409, r.text
    body = r.json()
    assert body["code"] == ErrorCode.REPORT_CONFLICT
    assert body["current"]["report_id"] == created["report_id"]
    assert body["current"]["markdown"] == "## Findings\nWind dominates."
    assert read_report_file(project, report_id) == "## Findings\nWind dominates."


def test_backchannel_save_report_with_no_token_on_an_existing_report_is_409(
    agent_client: TestClient, db: Session
) -> None:
    """A missing token on a session that already has a report is treated the
    same as a stale one: nothing written, the 409 carries the current copy."""
    test_user = add_user(db)
    project = _add_project(db, test_user)
    token = _mint_turn(db, test_user, project)
    created = _create_report(agent_client, token)
    report_id = uuid.UUID(created["report_id"])

    r = agent_client.post(
        f"{AGENT_PREFIX}/reports",
        json={"markdown": "## A\nclobber"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 409, r.text
    assert read_report_file(project, report_id) == "## Findings\nWind dominates."


def test_backchannel_first_save_creates_findings_and_binds_it(
    agent_client: TestClient, db: Session
) -> None:
    test_user = add_user(db)
    token, session, _project = _mint_turn_with_project(db, test_user)

    r = agent_client.post(
        f"{AGENT_PREFIX}/reports",
        json={"markdown": "## A\nfirst"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 201, r.text
    assert r.json()["name"] == "Findings"
    db.refresh(session)
    assert str(session.report_id) == r.json()["report_id"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _edit(client: TestClient, token: str, old: str, new: str):
    return client.post(
        f"{AGENT_PREFIX}/reports/edit",
        json={"old_string": old, "new_string": new},
        headers=_auth(token),
    )


def test_backchannel_edit_applies_a_unique_snippet_and_returns_a_new_token(
    agent_client: TestClient, db: Session
) -> None:
    test_user = add_user(db)
    project = _add_project(db, test_user)
    token = _mint_turn(db, test_user, project)
    created = _create_report(agent_client, token)

    r = _edit(agent_client, token, "Wind dominates", "Solar dominates")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["markdown"] == "## Findings\nSolar dominates."
    assert body["updated_at"] != created["updated_at"]
    assert body["ref"] == created["ref"]
    assert (
        read_report_file(project, uuid.UUID(created["report_id"]))
        == "## Findings\nSolar dominates."
    )


def test_backchannel_edit_refuses_a_missing_or_repeated_snippet(
    agent_client: TestClient, db: Session
) -> None:
    test_user = add_user(db)
    project = _add_project(db, test_user)
    token = _mint_turn(db, test_user, project)
    first = agent_client.post(
        f"{AGENT_PREFIX}/reports",
        json={"markdown": "a b a"},
        headers=_auth(token),
    ).json()
    path_text = lambda: read_report_file(  # noqa: E731
        project, uuid.UUID(first["report_id"])
    )

    missing = _edit(agent_client, token, "zzz", "y")
    repeated = _edit(agent_client, token, "a", "y")
    # An empty snippet only matches an empty document.
    empty = _edit(agent_client, token, "", "y")

    assert missing.status_code == 422
    assert missing.json()["detail"] == "old_string not found in the report"
    assert repeated.status_code == 422
    assert repeated.json()["detail"] == (
        "old_string is not unique in the report (2 matches), add more context"
    )
    assert empty.status_code == 422
    assert path_text() == "a b a"


def test_backchannel_first_edit_creates_findings_and_binds_it(
    agent_client: TestClient, db: Session
) -> None:
    test_user = add_user(db)
    token, session, project = _mint_turn_with_project(db, test_user)

    r = _edit(agent_client, token, "", "### Headline\n")

    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Findings"
    assert r.json()["markdown"] == "### Headline\n"
    db.refresh(session)
    assert str(session.report_id) == r.json()["report_id"]
    assert read_report_file(project, session.report_id) == "### Headline\n"


def test_backchannel_refused_first_edit_creates_no_row(
    agent_client: TestClient, db: Session
) -> None:
    test_user = add_user(db)
    token, session, project = _mint_turn_with_project(db, test_user)

    r = _edit(agent_client, token, "something", "else")

    assert r.status_code == 422
    db.refresh(session)
    assert session.report_id is None
    assert db.query(Report).filter_by(project_id=project.id).count() == 0


def test_backchannel_edit_between_read_and_save_makes_the_save_409(
    agent_client: TestClient, db: Session
) -> None:
    test_user = add_user(db)
    project = _add_project(db, test_user)
    token = _mint_turn(db, test_user, project)
    created = _create_report(agent_client, token)
    read = agent_client.get(f"{AGENT_PREFIX}/reports", headers=_auth(token)).json()
    assert _edit(agent_client, token, "Wind", "Solar").status_code == 200

    r = agent_client.post(
        f"{AGENT_PREFIX}/reports",
        json={"markdown": "clobber", "updated_at": read["updated_at"]},
        headers=_auth(token),
    )

    assert r.status_code == 409, r.text
    assert r.json()["current"]["markdown"] == "## Findings\nSolar dominates."
    assert (
        read_report_file(project, uuid.UUID(created["report_id"]))
        == "## Findings\nSolar dominates."
    )


def test_backchannel_two_edits_on_different_snippets_both_persist(
    agent_client: TestClient, db: Session
) -> None:
    test_user = add_user(db)
    project = _add_project(db, test_user)
    token = _mint_turn(db, test_user, project)
    created = agent_client.post(
        f"{AGENT_PREFIX}/reports",
        json={"markdown": "one two"},
        headers=_auth(token),
    ).json()

    assert _edit(agent_client, token, "one", "1").status_code == 200
    assert _edit(agent_client, token, "two", "2").status_code == 200

    assert read_report_file(project, uuid.UUID(created["report_id"])) == "1 2"


def test_backchannel_edit_keeps_cells_and_refs_byte_for_byte(
    agent_client: TestClient, db: Session
) -> None:
    test_user = add_user(db)
    project = _add_project(db, test_user)
    token = _mint_turn(db, test_user, project)
    nid = uuid.uuid4()
    rid = uuid.uuid4()
    doc = (
        'intro TODO\n\n```{python}\nx = networks["a"]\nprint(x)  \n```\n\n'
        f':network{{id="{nid}"}} and :run{{id="{rid}"}}\n'
    )
    created = agent_client.post(
        f"{AGENT_PREFIX}/reports", json={"markdown": doc}, headers=_auth(token)
    ).json()

    assert _edit(agent_client, token, "TODO", "done").status_code == 200

    assert read_report_file(project, uuid.UUID(created["report_id"])) == doc.replace(
        "TODO", "done"
    )


def test_backchannel_edit_routes_into_a_bound_report(
    agent_client: TestClient, db: Session
) -> None:
    test_user = add_user(db)
    project = _add_project(db, test_user)
    existing = create_report(db, project, "Overview", "hello world")
    session = AgentSession(
        user_id=test_user.id, project_id=project.id, report_id=existing.id
    )
    db.add(session)
    db.flush()
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    token = mint_turn_token(test_user.id, turn.id)

    r = _edit(agent_client, token, "world", "there")

    assert r.status_code == 200, r.text
    assert r.json()["report_id"] == str(existing.id)
    assert r.json()["name"] == "Overview"
    assert read_report_file(project, existing.id) == "hello there"


def test_concurrent_edits_on_different_snippets_both_persist(
    engine_db: Session,
) -> None:
    """Two writers at once: the row lock serialises them (Postgres; SQLite's
    single writer is covered sequentially above)."""
    if engine_db.get_bind().dialect.name != "postgresql":
        pytest.skip("row lock only exercised on Postgres")
    from concurrent.futures import ThreadPoolExecutor

    from pypsa_app.backend.services.agent.session_report import edit_session_report

    user = add_user(engine_db)
    project = _add_project(engine_db, user)
    session = AgentSession(user_id=user.id, project_id=project.id)
    engine_db.add(session)
    engine_db.flush()
    create_session_dir(project, session.id)
    engine_db.commit()
    edit_session_report(engine_db, session, "", "one two")

    def work(old: str, new: str) -> None:
        with new_session() as db2:
            s2 = db2.get(AgentSession, session.id)
            edit_session_report(db2, s2, old, new)

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(work, "one", "1"), pool.submit(work, "two", "2")]
        for f in futures:
            f.result()

    engine_db.refresh(session)
    assert read_report_file(project, session.report_id) == "1 2"


def test_backchannel_member_removed_from_project_is_404_on_networks(
    agent_client: TestClient, db: Session
) -> None:
    """The owner's role is re-resolved on every back-channel call, not cached."""
    owner = add_user(db)
    project = _add_project(db, owner)
    member = add_user(db)
    membership = add_member(db, project, member, ProjectRole.VIEWER)
    token = _mint_turn(db, member, project)
    db.delete(membership)
    db.commit()

    r = agent_client.get(
        f"{AGENT_PREFIX}/networks", headers={"Authorization": f"Bearer {token}"}
    )

    assert r.status_code == 404


def test_backchannel_viewer_token_reads_but_cannot_write(
    agent_client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = _add_project(db, owner)
    _mark_workflow_cloned(project)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    token = _mint_turn(db, viewer, project)

    write = agent_client.post(
        f"{AGENT_PREFIX}/reports",
        json={"markdown": "## A\nx"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert write.status_code == 403

    read = agent_client.get(
        f"{AGENT_PREFIX}/artifacts/check", headers={"Authorization": f"Bearer {token}"}
    )
    assert read.status_code == 200


def test_backchannel_editor_token_creates_a_report_in_the_sessions_project(
    agent_client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = _add_project(db, owner)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    token = _mint_turn(db, editor, project)

    body = _create_report(agent_client, token)

    report = db.get(Report, uuid.UUID(body["report_id"]))
    assert report is not None
    assert report.project_id == project.id


def _add_network(
    db: Session, owner: User, name: str, project: "Project", tmp_path: Path
) -> Network:
    """A `Network` row in `project`, backed by a real (empty) record on disk.

    The agent-facing listing omits a network whose record has gone missing,
    so a caller wanting to be found in that listing needs a real record.
    """
    record_path = tmp_path / "records" / uuid.uuid4().hex
    write_network_record(pypsa.Network(), record_path)
    network = Network(
        project_id=project.id,
        name=name,
        filename=f"{name}.nc",
        record_path=str(record_path),
    )
    db.add(network)
    db.commit()
    return network


def _mint_turn(db: Session, user: User, project: "Project") -> str:
    """A session in ``project`` with one turn for the user, and the turn's token.

    Creates the session's dir eagerly, mirroring what the create-session route
    does.
    """
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.flush()
    create_session_dir(project, session.id)
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return mint_turn_token(user.id, turn.id)


def _network_names(client: TestClient, token: str) -> set[str]:
    r = client.get(
        f"{AGENT_PREFIX}/networks", headers={"Authorization": f"Bearer {token}"}
    )
    assert r.status_code == 200, r.text
    return {n["name"] for n in r.json()}


def test_backchannel_lists_only_the_sessions_project(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    test_user = add_user(db)
    project = _add_project(db, test_user)
    _add_network(db, test_user, "inside", project, tmp_path)
    _add_network(db, test_user, "outside", _add_project(db, test_user), tmp_path)
    _add_network(db, test_user, "other-project", _add_project(db, test_user), tmp_path)

    names = _network_names(agent_client, _mint_turn(db, test_user, project))

    assert names == {"inside"}


def _new_project_id(db: Session) -> str:
    return str(_add_project(db, _caller(db)).id)


def _create_session(agent_client, project_id: str) -> str:
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "chat", "project_id": project_id}
    )
    assert r.status_code == 201
    return r.json()["id"]


def test_session_create_rejects_a_model_outside_the_allowed_list(
    agent_client, db: Session, monkeypatch
) -> None:
    stub_models_fetch(monkeypatch, {"data": [{"id": "model-a"}]})
    seed_agent_models(db, "model-a")
    project = _add_project(db, _caller(db))

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "chat",
            "model": "not-allowed",
            "project_id": str(project.id),
        },
    )
    assert r.status_code == 422
    assert r.json()["detail"] == "Model is not in the allowed list"

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "chat", "model": "model-a", "project_id": str(project.id)},
    )
    assert r.status_code == 201
    assert r.json()["model"] == "model-a"


def test_session_model_selection(agent_client, db: Session, monkeypatch) -> None:
    stub_models_fetch(monkeypatch, {"data": [{"id": "model-a"}, {"id": "model-b"}]})
    seed_agent_models(db, "model-a", "model-b")
    project = _add_project(db, _caller(db))

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "chat", "project_id": str(project.id)},
    )
    assert r.status_code == 201
    assert r.json()["model"] is None

    session_id = r.json()["id"]
    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"model": "model-b"}
    )
    assert r.status_code == 200
    assert r.json()["model"] == "model-b"

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"model": "not-allowed"}
    )
    assert r.status_code == 422

    # An empty body says nothing about the model, so it keeps the one it has.
    r = agent_client.patch(f"{AGENT_PREFIX}/sessions/{session_id}", json={})
    assert r.status_code == 200
    assert r.json()["model"] == "model-b"

    # An explicit null is what resets it to the instance default.
    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"model": None}
    )
    assert r.status_code == 200
    assert r.json()["model"] is None

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "x", "model": "not-allowed", "project_id": str(project.id)},
    )
    assert r.status_code == 422


def test_update_other_users_session_is_404(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    r = other_user_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"model": None}
    )
    assert r.status_code == 404


def test_new_session_has_no_skills_and_no_switching_fields(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")

    assert r.status_code == 200, r.text
    assert "agent_options" not in r.json()
    assert "active_agent" not in r.json()
    row = db.get(AgentSession, uuid.UUID(session_id))
    assert row is not None
    assert row.skills == []


def test_activate_routes_are_gone(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/activate-agent",
        json={"agent": "assistant"},
    )

    assert r.status_code in (404, 405)


def test_create_session_creates_its_dir_eagerly(
    agent_client: TestClient, db: Session
) -> None:
    """A session with a project gets its `sessions/{id}/` dir at create time,
    with no clone gate, and an empty specs.yaml scaffold, the context a
    session outside the study carries; no Findings row yet."""
    project = _add_project(db, _caller(db))
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "chat", "project_id": str(project.id)},
    )
    assert r.status_code == 201, r.text
    session_id = uuid.UUID(r.json()["id"])

    sdir = session_dir(project, session_id)
    assert sdir.is_dir()
    assert (sdir / "specs.yaml").is_file()
    assert r.json()["report_id"] is None
    specs = agent_client.get(
        f"{AGENT_PREFIX}/sessions/{session_id}/artifacts/specs.yaml"
    )
    assert specs.status_code == 200, specs.text
    assert "schema_version" in specs.json()["content"]


def test_session_crud(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    listed = agent_client.get(f"{AGENT_PREFIX}/sessions/").json()
    assert [s["id"] for s in listed] == [session_id]
    assert (
        agent_client.delete(f"{AGENT_PREFIX}/sessions/{session_id}").status_code == 204
    )
    assert agent_client.get(f"{AGENT_PREFIX}/sessions/").json() == []


def test_deleting_a_session_keeps_its_report(
    agent_client: TestClient, db: Session
) -> None:
    """A report is a project deliverable, not scratch space that dies with
    its chat: the FK is SET NULL, so the row survives its session's delete."""
    admin = db.scalars(select(User).where(User.username == "system")).one()
    project = _add_project(db, admin)
    token = _mint_turn(db, admin, project)
    session = db.scalars(
        select(AgentSession).where(AgentSession.project_id == project.id)
    ).one()

    body = _create_report(agent_client, token)
    report_id = uuid.UUID(body["report_id"])
    session_id = session.id

    r = agent_client.delete(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 204

    db.expire_all()
    remaining = db.scalars(
        select(AgentSession).where(AgentSession.id == session_id)
    ).first()
    assert remaining is None
    report = db.get(Report, report_id)
    assert report is not None
    assert report.project_id == project.id


def test_get_session_returns_own_session(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == session_id
    assert body["monitors"] == []
    assert body["live_message_id"] is None


def test_get_session_live_message_id_tracks_the_streaming_message(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    message = AgentMessage(
        session_id=uuid.UUID(session_id), role="assistant", parts={}, status="streaming"
    )
    db.add(message)
    db.commit()

    body = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()

    assert body["live_message_id"] == str(message.id)


def test_list_sessions_live_message_id_tracks_the_streaming_message(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    message = AgentMessage(
        session_id=uuid.UUID(session_id), role="assistant", parts={}, status="streaming"
    )
    db.add(message)
    db.commit()

    assert _session_row(agent_client, session_id)["live_message_id"] == str(message.id)


def test_get_session_attaches_monitors(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.TASK,
        subject_id=uuid.uuid4(),
        name="workflow clone",
        message="watching the task",
    )

    body = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()

    assert [m["id"] for m in body["monitors"]] == [str(monitor.id)]


def test_get_other_users_session_is_404(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 404


def test_get_random_session_id_is_404(agent_client) -> None:
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{uuid.uuid4()}")
    assert r.status_code == 404


def _link_run(
    app: FastAPI,
    db: Session,
    session_id: str,
    *,
    status: RunStatus,
) -> Run:
    session = db.get(AgentSession, uuid.UUID(session_id))
    project = Project(name="p")
    project.members.append(
        ProjectMember(user_id=session.user_id, role=ProjectRole.OWNER)
    )
    db.add(project)
    db.flush()
    run = Run(
        id=uuid.uuid4(),
        backend_id=_add_backend(app, db).id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=status,
        agent_session_id=session.id,
    )
    db.add(run)
    db.commit()
    return run


def _session_row(agent_client, session_id: str) -> dict:
    rows = agent_client.get(f"{AGENT_PREFIX}/sessions/").json()
    return next(s for s in rows if s["id"] == session_id)


def test_session_monitors_empty_without_armed_monitors(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    assert _session_row(agent_client, session_id)["monitors"] == []


def test_session_monitors_lists_run_and_task_ordered_by_arming_time(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    run = _link_run(agent_client.app, db, session_id, status=RunStatus.RUNNING)
    run_monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="cfg.yaml",
        message="watching the run",
    )
    task_monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.TASK,
        subject_id=uuid.uuid4(),
        name="workflow clone",
        message="watching the task",
    )

    monitors = _session_row(agent_client, session_id)["monitors"]

    assert [m["id"] for m in monitors] == [str(run_monitor.id), str(task_monitor.id)]
    assert monitors[0]["kind"] == "run"
    assert monitors[0]["subject_id"] == str(run.id)
    assert monitors[0]["run_status"] == "RUNNING"
    assert monitors[1]["kind"] == "task"
    assert monitors[1]["run_status"] is None


def test_session_monitors_shows_a_fired_monitor_as_pending_until_delivered(
    agent_client, db: Session
) -> None:
    """A settled (fired/expired) monitor stays in the monitors list, with its
    settled state and ``settled_at``, until ``delivered_message_id`` is set --
    it disappears only once the resume turn's event message actually claims
    it, never merely on settling."""
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    run = _link_run(agent_client.app, db, session_id, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="cfg.yaml",
        message="watching the run",
    )
    monitor.state = MonitorState.FIRED
    monitor.settled_at = monitors_module.utcnow()
    db.commit()

    monitors = _session_row(agent_client, session_id)["monitors"]
    assert [m["id"] for m in monitors] == [str(monitor.id)]
    assert monitors[0]["state"] == "fired"
    assert monitors[0]["settled_at"] is not None

    monitor.delivered_message_id = uuid.uuid4()
    db.commit()

    assert _session_row(agent_client, session_id)["monitors"] == []


def test_post_message_delivers_a_fired_monitor_inline_and_clears_it(
    agent_client, app: FastAPI, db: Session, monkeypatch
) -> None:
    """A monitor fired before the user's next message must not wait on a
    resume turn that will never come: opening that turn claims it inline
    through `monitor_context`, stamping `delivered_message_id` with the new
    turn's own prompt row, so the outcome reaches the model right away and
    the monitor drops out of the session's `monitors` list for good instead
    of showing "pending" forever."""
    started: dict = {}
    monkeypatch.setattr(
        app.state.turns, "start", lambda spec: started.update(monitors=spec.monitors)
    )

    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    run = _link_run(app, db, session_id, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="cfg.yaml",
        message="watching the run",
    )
    monitor.state = MonitorState.FIRED
    monitor.settled_at = monitors_module.utcnow()
    db.commit()
    assert _session_row(agent_client, session_id)["monitors"] != []

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages",
        json={"content": "what happened?"},
    )
    assert r.status_code == 200

    # The note delivery happened: the opened turn's own spec carried it.
    assert len(started["monitors"]["notes"]) == 1
    assert str(run.id) in started["monitors"]["notes"][0]

    assert (
        agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()["monitors"]
        == []
    )
    with new_session() as fresh:
        refreshed = fresh.get(AgentMonitor, monitor.id)
        assert refreshed is not None
        prompt_row = fresh.scalars(
            select(AgentMessage).where(
                AgentMessage.session_id == uuid.UUID(session_id),
                AgentMessage.role == "user",
            )
        ).one()
        assert refreshed.delivered_message_id == prompt_row.id


def test_session_monitors_drops_a_cleared_monitor(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    run = _link_run(agent_client.app, db, session_id, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="cfg.yaml",
        message="watching the run",
    )
    monitor.state = MonitorState.CLEARED
    monitor.settled_at = monitors_module.utcnow()
    db.commit()

    assert _session_row(agent_client, session_id)["monitors"] == []


def test_agent_session_response_model_validate_does_not_select_monitor_rows(
    agent_client, db: Session
) -> None:
    """``model_validate(session)`` must never touch (and so never lazy-load)
    ``AgentSession.monitor_rows``. An earlier fix routed the field through a
    ``mode="before"`` validator that discarded the rows only after
    ``from_attributes`` had already loaded them, one query per session in
    ``list_sessions``.
    """
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="a.yaml",
        message="watching",
    )
    db.expire_all()
    fresh = db.get(AgentSession, uuid.UUID(session_id))

    statements: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        AgentSessionResponse.model_validate(fresh)
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert not any("agent_monitors" in s for s in statements)


def test_agent_session_response_explicit_monitors_kwarg_survives_validation() -> None:
    """A direct construction with ``monitors=[...]`` must keep the value, the
    field name carries no alias or before-validator that could silently
    empty it, unlike the earlier (buggy) fix for the ORM name collision.
    """
    monitor = MonitorResponse(
        id=uuid.uuid4(),
        kind="run",
        subject_id=uuid.uuid4(),
        name="a.yaml",
        state="armed",
        started_at=datetime.now(UTC),
    )

    response = AgentSessionResponse(
        id=uuid.uuid4(),
        name="s",
        model=None,
        project_id=uuid.uuid4(),
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        monitors=[monitor],
    )

    assert response.monitors == [monitor]


def test_event_role_message_serializes(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    db.add(
        AgentMessage(
            session_id=uuid.UUID(session_id),
            role="event",
            parts={
                "version": 1,
                "parts": [
                    {"type": "text", "text": "Run finished with status COMPLETED."},
                    {"type": "run-ref", "run_id": str(uuid.uuid4()), "name": "cfg"},
                ],
            },
        )
    )
    db.commit()

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages")
    assert r.status_code == 200
    msg = r.json()[0]
    assert msg["role"] == "event"
    assert [p["type"] for p in msg["parts"]["parts"]] == ["text", "run-ref"]


def _store_call(db: Session, session_id: str, part: dict) -> None:
    db.add(
        AgentMessage(
            session_id=uuid.UUID(session_id),
            role="assistant",
            status="complete",
            parts={"version": 1, "parts": [part]},
        )
    )
    db.commit()


def test_a_stored_call_serves_its_whole_result_while_the_list_keeps_the_preview(
    agent_client, db: Session
) -> None:
    session_id = _create_session(agent_client, _new_project_id(db))
    brief = {"topic": {"id": "capacity-expansion"}, "flags": ["x" * 500]}
    _store_call(
        db,
        session_id,
        {
            "type": "tool-call",
            "id": "fc_1",
            "name": "scope_question",
            "args": {"question": "expansion"},
            "summary": '{"topic": {"id": "capacity-expansion"}, "fl',
            "result": brief,
        },
    )

    listed = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages")
    assert listed.status_code == 200
    part = listed.json()[0]["parts"]["parts"][0]
    assert "result" not in part

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/calls/fc_1")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "scope_question"
    assert body["args"] == {"question": "expansion"}
    assert body["result"] == brief
    assert body["agent"] is None
    assert body["message_id"] == listed.json()[0]["id"]


def test_a_nested_agents_call_resolves_with_its_attribution(
    agent_client, db: Session
) -> None:
    session_id = _create_session(agent_client, _new_project_id(db))
    _store_call(
        db,
        session_id,
        {
            "type": "tool-call",
            "id": "n1",
            "name": "get_topic_card",
            "args": {"topic_id": "capacity-expansion"},
            "summary": "{",
            "result": {"approach": "…"},
            "agent": "scoper",
            "parent_id": "fc_1",
        },
    )
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/calls/n1")
    assert r.status_code == 200
    assert r.json()["agent"] == "scoper"
    assert r.json()["parent_id"] == "fc_1"


def test_a_call_without_a_stored_result_reads_as_null(
    agent_client, db: Session
) -> None:
    session_id = _create_session(agent_client, _new_project_id(db))
    _store_call(
        db,
        session_id,
        {"type": "tool-call", "id": "c1", "name": "x", "args": {}, "summary": ""},
    )
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/calls/c1")
    assert r.status_code == 200
    assert r.json()["result"] is None


def test_a_call_stored_before_results_were_kept_reads_the_model_history(
    agent_client, db: Session
) -> None:
    session_id = _create_session(agent_client, _new_project_id(db))
    db.add(
        AgentMessage(
            session_id=uuid.UUID(session_id),
            role="assistant",
            status="complete",
            parts={
                "version": 1,
                "parts": [
                    {
                        "type": "tool-call",
                        "id": "fc_1",
                        "name": "scope_question",
                        "args": {},
                        "summary": "{",
                    }
                ],
            },
            model_messages=[
                {"kind": "request", "parts": [{"part_kind": "user-prompt"}]},
                {
                    "kind": "response",
                    "parts": [
                        {"part_kind": "tool-call", "tool_call_id": "fc_1", "args": "{}"}
                    ],
                },
                {
                    "kind": "request",
                    "parts": [
                        {
                            "part_kind": "tool-return",
                            "tool_call_id": "fc_1",
                            "content": {"topic": {"id": "capacity-expansion"}},
                        }
                    ],
                },
            ],
        )
    )
    db.commit()
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/calls/fc_1")
    assert r.status_code == 200
    assert r.json()["result"] == {"topic": {"id": "capacity-expansion"}}


def test_an_unknown_call_is_404(agent_client, db: Session) -> None:
    session_id = _create_session(agent_client, _new_project_id(db))
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/calls/nope")
    assert r.status_code == 404


def test_a_strangers_call_lookup_is_404(agent_client, other_user_client, db) -> None:
    session_id = _create_session(agent_client, _new_project_id(db))
    _store_call(
        db,
        session_id,
        {"type": "tool-call", "id": "c1", "name": "x", "args": {}, "summary": ""},
    )
    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/calls/c1")
    assert r.status_code == 404


def _seed_reply(
    db: Session,
    session_id: str,
    role: str,
    text: str,
    *,
    prompt_id: uuid.UUID | None = None,
    active: bool = True,
    status: str = "complete",
    seconds: int = 0,
) -> AgentMessage:
    message = AgentMessage(
        session_id=uuid.UUID(session_id),
        role=role,
        parts={"version": 1, "parts": [{"type": "text", "text": text}]},
        status=status,
        prompt_id=prompt_id,
        active=active,
        created_at=datetime(2024, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds),
    )
    db.add(message)
    db.commit()
    return message


def _listed(agent_client, session_id: str) -> dict[str, dict]:
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages")
    assert r.status_code == 200
    return {m["parts"]["parts"][0]["text"]: m for m in r.json()}


def test_list_hides_superseded_rows_and_versions_the_last_reply(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    prompt = _seed_reply(db, session_id, "user", "q", seconds=0)
    _seed_reply(
        db, session_id, "assistant", "v1", prompt_id=prompt.id, active=False, seconds=1
    )
    _seed_reply(db, session_id, "assistant", "v2", prompt_id=prompt.id, seconds=2)

    listed = _listed(agent_client, session_id)

    assert set(listed) == {"q", "v2"}
    assert (listed["v2"]["version_index"], listed["v2"]["version_count"]) == (2, 2)
    assert listed["q"]["version_index"] is None


def test_list_versions_are_null_on_frozen_and_single_version_replies(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    first = _seed_reply(db, session_id, "user", "q1", seconds=0)
    _seed_reply(
        db,
        session_id,
        "assistant",
        "a1-old",
        prompt_id=first.id,
        active=False,
        seconds=1,
    )
    _seed_reply(db, session_id, "assistant", "a1", prompt_id=first.id, seconds=2)
    second = _seed_reply(db, session_id, "user", "q2", seconds=3)
    _seed_reply(db, session_id, "assistant", "a2", prompt_id=second.id, seconds=4)

    listed = _listed(agent_client, session_id)

    for text in ("a1", "a2"):
        assert listed[text]["version_index"] is None
        assert listed[text]["version_count"] is None


def test_other_users_session_is_404(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages")
    assert r.status_code == 404


def _assert_every_route_is_404(agent_client: TestClient, session_id: str) -> None:
    """Every read and write on someone else's session 404s, uniformly."""
    assert agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").status_code == 404
    assert (
        agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages").status_code
        == 404
    )
    assert (
        agent_client.patch(
            f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "x"}
        ).status_code
        == 404
    )
    assert (
        agent_client.post(
            f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "hi"}
        ).status_code
        == 404
    )
    assert (
        agent_client.get(
            f"{AGENT_PREFIX}/sessions/{session_id}/events?message={uuid.uuid4()}"
        ).status_code
        == 404
    )
    assert (
        agent_client.delete(f"{AGENT_PREFIX}/sessions/{session_id}").status_code == 404
    )


def test_a_stranger_is_404_on_every_route_of_someone_elses_session(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    _assert_every_route_is_404(other_user_client, session_id)


def test_another_project_member_is_404_on_someone_elses_session(
    app: FastAPI, agent_client: TestClient, db: Session
) -> None:
    """A session is private to its creator, unlike shared state such as a network."""
    project = _add_project(db, _caller(db))
    session_id = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "c", "project_id": str(project.id)}
    ).json()["id"]
    member = add_user(db)
    add_member(db, project, member, ProjectRole.EDITOR)
    authenticate_as(app, member)

    _assert_every_route_is_404(agent_client, session_id)


def test_an_admin_is_404_on_someone_elses_session(
    app: FastAPI, agent_client: TestClient, db: Session
) -> None:
    """Even the admin capability stops at session privacy. The admin-only
    door is routes/admin/sessions.py instead of a widened ordinary route."""
    stranger = add_user(db)
    authenticate_as(app, stranger)
    project = _add_project(db, stranger)
    session_id = _create_session(agent_client, str(project.id))
    authenticate_as(app, _caller(db))

    _assert_every_route_is_404(agent_client, session_id)


def _put_in_project(db: Session, session_id: str, *, instance_visible: bool) -> None:
    session = db.get(AgentSession, uuid.UUID(session_id))
    project = Project(
        name="p",
        instance_visible=instance_visible,
    )
    project.members.append(
        ProjectMember(user_id=session.user_id, role=ProjectRole.OWNER)
    )
    db.add(project)
    db.flush()
    session.project_id = project.id
    db.commit()


def test_a_strangers_session_stays_hidden_even_in_a_public_project(
    agent_client, other_user_client, db: Session
) -> None:
    """``instance_visible`` only ever widens project access, never who may
    reach someone else's session."""
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    _put_in_project(db, session_id, instance_visible=True)

    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages")
    assert r.status_code == 404


def test_session_in_a_private_project_stays_hidden(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    _put_in_project(db, session_id, instance_visible=False)

    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages")
    assert r.status_code == 404


def test_a_stranger_never_sees_another_s_session_in_their_list(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    _put_in_project(db, session_id, instance_visible=True)

    assert other_user_client.get(f"{AGENT_PREFIX}/sessions/").json() == []


def _caller(db: Session) -> User:
    """The admin the app fixture authenticates as."""
    return db.scalar(select(User).where(User.username == "system"))


def _add_project(db: Session, owner: User) -> Project:
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def test_session_created_with_instructions_returns_them(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "chat",
            "instructions": "Answer in French.",
            "project_id": str(project.id),
        },
    )
    assert r.status_code == 201
    assert r.json()["instructions"] == "Answer in French."


def test_session_created_with_study_type_returns_it(agent_client, db: Session) -> None:
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "project_id": _new_project_id(db),
            "name": "chat",
            "study_type": "transmission-planning",
        },
    )
    assert r.status_code == 201
    assert r.json()["study_type"] == "transmission-planning"


def test_session_created_without_a_study_type_has_none(
    agent_client, db: Session
) -> None:
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"project_id": _new_project_id(db), "name": "chat"},
    )
    assert r.status_code == 201
    assert r.json()["study_type"] is None


def test_session_created_with_unknown_study_type_is_422(
    agent_client, db: Session
) -> None:
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"project_id": _new_project_id(db), "name": "chat", "study_type": "nope"},
    )
    assert r.status_code == 422
    assert "Unknown study type" in r.json()["detail"]


def test_session_patch_cannot_change_the_study_type(agent_client, db: Session) -> None:
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "project_id": _new_project_id(db),
            "name": "chat",
            "study_type": "storage-dispatch",
        },
    )
    session_id = r.json()["id"]

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}",
        json={"name": "renamed", "study_type": "capacity-expansion"},
    )

    assert r.status_code == 200
    assert r.json()["study_type"] == "storage-dispatch"


def test_session_created_with_blank_instructions_stores_null(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "chat", "instructions": "", "project_id": str(project.id)},
    )
    assert r.status_code == 201
    assert r.json()["instructions"] is None


def test_session_patch_null_clears_instructions(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "chat",
            "instructions": "Answer in French.",
            "project_id": str(project.id),
        },
    )
    session_id = r.json()["id"]

    cleared = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"instructions": None}
    )

    assert cleared.status_code == 200
    assert cleared.json()["instructions"] is None


def test_session_patch_without_instructions_keeps_them(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "chat",
            "instructions": "Answer in French.",
            "project_id": str(project.id),
        },
    )
    session_id = r.json()["id"]

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "renamed"}
    )

    assert r.status_code == 200
    assert r.json()["instructions"] == "Answer in French."


def test_session_patch_blank_instructions_stores_null(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "chat",
            "instructions": "Answer in French.",
            "project_id": str(project.id),
        },
    )
    session_id = r.json()["id"]

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"instructions": ""}
    )

    assert r.status_code == 200
    assert r.json()["instructions"] is None


def test_session_rename(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "Q1 scenarios"}
    )

    assert r.status_code == 200
    assert r.json()["name"] == "Q1 scenarios"


def test_null_name_patch_is_a_no_op(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "Q1 scenarios"}
    )

    r = agent_client.patch(f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": None})

    assert r.status_code == 200
    assert r.json()["name"] == "Q1 scenarios"


def test_empty_patch_leaves_name_and_model_alone(
    agent_client, db: Session, monkeypatch
) -> None:
    stub_models_fetch(monkeypatch, {"data": [{"id": "model-a"}]})
    seed_agent_models(db, "model-a")
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}",
        json={"name": "Q1 scenarios", "model": "model-a"},
    )

    r = agent_client.patch(f"{AGENT_PREFIX}/sessions/{session_id}", json={})

    assert r.status_code == 200
    assert r.json()["name"] == "Q1 scenarios"
    assert r.json()["model"] == "model-a"


def test_patching_only_the_model_keeps_the_name(
    agent_client, db: Session, monkeypatch
) -> None:
    stub_models_fetch(monkeypatch, {"data": [{"id": "model-a"}]})
    seed_agent_models(db, "model-a")
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "Q1 scenarios"}
    )

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"model": "model-a"}
    )

    assert r.status_code == 200
    assert r.json()["name"] == "Q1 scenarios"
    assert r.json()["model"] == "model-a"


def test_renaming_another_users_session_is_404(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    r = other_user_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "mine now"}
    )

    assert r.status_code == 404


def test_omitted_project_id_is_422(agent_client) -> None:
    res = agent_client.post(f"{AGENT_PREFIX}/sessions/", json={"name": "c"})

    assert res.status_code == 422


def test_a_session_can_be_created_inside_a_project(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "c", "project_id": str(project.id)}
    )

    assert res.status_code == 201
    assert res.json()["project_id"] == str(project.id)


def test_creating_a_session_in_someone_elses_project_is_404(
    app: FastAPI, agent_client, db: Session
) -> None:
    stranger_project = _add_project(db, add_user(db))
    authenticate_as(app, add_user(db))

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "c", "project_id": str(stranger_project.id)},
    )

    assert res.status_code == 404


def test_viewer_creating_a_session_is_403(
    app: FastAPI, agent_client, db: Session
) -> None:
    project = _add_project(db, add_user(db))
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "c", "project_id": str(project.id)}
    )

    assert res.status_code == 403


def test_editor_creating_a_session_succeeds(
    app: FastAPI, agent_client, db: Session
) -> None:
    project = _add_project(db, add_user(db))
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "c", "project_id": str(project.id)}
    )

    assert res.status_code == 201
    assert res.json()["project_id"] == str(project.id)


def test_creating_a_session_with_a_report_binds_it(
    app: FastAPI, agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    report = create_report(db, project, "Overview", "")

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "c",
            "project_id": str(project.id),
            "report_id": str(report.id),
        },
    )

    assert res.status_code == 201, res.text
    assert res.json()["report_id"] == str(report.id)
    session = db.get(AgentSession, uuid.UUID(res.json()["id"]))
    assert session is not None
    assert session.report_id == report.id


def test_creating_a_session_with_a_report_in_another_project_is_404(
    app: FastAPI, agent_client, db: Session
) -> None:
    """A report id never leaks across projects: a report the caller can edit
    in a different project is refused the same as an unknown one."""
    project = _add_project(db, _caller(db))
    other_project = _add_project(db, _caller(db))
    report = create_report(db, other_project, "Elsewhere", "")

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "c",
            "project_id": str(project.id),
            "report_id": str(report.id),
        },
    )

    assert res.status_code == 404


def test_creating_a_session_with_an_unknown_report_id_is_404(
    app: FastAPI, agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "c",
            "project_id": str(project.id),
            "report_id": str(uuid.uuid4()),
        },
    )

    assert res.status_code == 404


def test_viewer_with_a_report_id_is_403_before_the_report_is_looked_at(
    app: FastAPI, agent_client, db: Session
) -> None:
    project = _add_project(db, add_user(db))
    report = create_report(db, project, "Overview", "")
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "c",
            "project_id": str(project.id),
            "report_id": str(report.id),
        },
    )

    assert res.status_code == 403


def test_creating_a_session_without_a_report_id_leaves_it_null(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")

    assert r.json()["report_id"] is None


def test_session_list_filters_by_project(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    inside = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "in", "project_id": str(project.id)}
    ).json()["id"]
    other_project = _add_project(db, _caller(db))
    _create_session(agent_client, str(other_project.id))

    in_project = agent_client.get(
        f"{AGENT_PREFIX}/sessions/",
        params={
            "filter_q": f'{{"type":"in","field":"project","values":["{project.id}"]}}'
        },
    )

    assert [s["id"] for s in in_project.json()] == [inside]


def test_post_message_starts_turn(
    agent_client, app: FastAPI, db: Session, monkeypatch
) -> None:
    started: dict = {}

    def fake_start_turn(spec) -> None:
        started["prompt"] = spec.prompt
        started["history"] = spec.history

    monkeypatch.setattr(app.state.turns, "start", fake_start_turn)
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "hello"}
    )
    assert r.status_code == 200
    assert started["prompt"] == "hello"
    assert started["history"] == []

    messages = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages").json()
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["status"] == "streaming"
    assert messages[1]["id"] == r.json()["message_id"]


@pytest.fixture
def stub_turn(app: FastAPI, monkeypatch) -> None:
    monkeypatch.setattr(app.state.turns, "start", lambda spec: None)


def _default_session(agent_client, project_id: str) -> str:
    """A session left at the default name, the one titling is allowed to rename."""
    r = agent_client.post(f"{AGENT_PREFIX}/sessions/", json={"project_id": project_id})
    assert r.status_code == 201
    assert r.json()["name"] == "New session"
    return r.json()["id"]


def _post(agent_client, session_id: str, content: str) -> httpx.Response:
    return agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": content}
    )


def test_viewer_demoted_after_starting_a_session_gets_403_on_next_message(
    app: FastAPI, agent_client, db: Session, stub_turn
) -> None:
    """The project role is re-checked on every turn, not just at session creation."""
    project = _add_project(db, add_user(db))
    editor = add_user(db)
    member = add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)
    session_id = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "c", "project_id": str(project.id)}
    ).json()["id"]
    assert _post(agent_client, session_id, "hello").status_code == 200

    member.role = ProjectRole.VIEWER
    db.commit()

    r = _post(agent_client, session_id, "again")
    assert r.status_code == 403


def _name(agent_client, session_id: str) -> str:
    listed = agent_client.get(f"{AGENT_PREFIX}/sessions/").json()
    return next(s["name"] for s in listed if s["id"] == session_id)


def test_first_message_titles_session(agent_client, stub_turn, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _default_session(agent_client, str(project.id))
    _post(agent_client, session_id, "  What is\n the peak   load?  ")
    assert _name(agent_client, session_id) == "What is the peak load?"


def test_long_first_message_is_truncated(agent_client, stub_turn, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _default_session(agent_client, str(project.id))
    _post(agent_client, session_id, "x" * 300)
    name = _name(agent_client, session_id)
    assert len(name) == 80
    assert name.endswith("…")


def test_second_message_keeps_title(agent_client, stub_turn, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _default_session(agent_client, str(project.id))
    _post(agent_client, session_id, "first")
    for message in db.scalars(select(AgentMessage)):
        message.status = "complete"
    db.commit()

    _post(agent_client, session_id, "second")
    assert _name(agent_client, session_id) == "first"


def test_untitled_session_is_not_retitled_by_a_later_message(
    agent_client, stub_turn, db: Session
) -> None:
    """A blank first message leaves the default name, no later message fills it."""
    project = _add_project(db, _caller(db))
    session_id = _default_session(agent_client, str(project.id))
    assert _post(agent_client, session_id, "   ").status_code == 200
    assert _name(agent_client, session_id) == "New session"

    for message in db.scalars(select(AgentMessage)):
        message.status = "complete"
    db.commit()

    _post(agent_client, session_id, "what is the peak load?")
    assert _name(agent_client, session_id) == "New session"


def test_custom_session_name_survives_first_message(
    agent_client, stub_turn, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    _post(agent_client, session_id, "hello")
    assert _name(agent_client, session_id) == "chat"


def test_post_message_passes_session_instructions_to_start_turn(
    agent_client, app: FastAPI, db: Session, monkeypatch
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(app.state.turns, "start", lambda spec: calls.append(spec))
    project = _add_project(db, _caller(db))
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "chat",
            "instructions": "Answer in French.",
            "project_id": str(project.id),
        },
    )
    session_id = r.json()["id"]

    _post(agent_client, session_id, "hello")

    assert calls[0].instructions == "Answer in French."


def test_post_message_passes_session_study_type_to_start_turn(
    agent_client, app: FastAPI, monkeypatch, db: Session
) -> None:
    calls: list[TurnSpec] = []
    monkeypatch.setattr(app.state.turns, "start", calls.append)
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "project_id": _new_project_id(db),
            "name": "chat",
            "study_type": "clean-procurement",
        },
    )
    session_id = r.json()["id"]

    _post(agent_client, session_id, "hello")

    assert calls[0].study_type == "clean-procurement"


def test_messages_expose_usage(agent_client, stub_turn, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _default_session(agent_client, str(project.id))
    r = _post(agent_client, session_id, "hello")
    assistant = db.get(AgentMessage, uuid.UUID(r.json()["message_id"]))
    assistant.input_tokens = 120
    assistant.output_tokens = 34
    db.commit()

    messages = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages").json()
    assert (messages[0]["input_tokens"], messages[0]["output_tokens"]) == (None, None)
    assert (messages[1]["input_tokens"], messages[1]["output_tokens"]) == (120, 34)


def test_second_message_while_streaming_conflicts(
    agent_client, app: FastAPI, db: Session, monkeypatch
) -> None:
    monkeypatch.setattr(app.state.turns, "start", lambda spec: None)
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "a"}
    )
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "b"}
    )
    assert r.status_code == 409


def test_events_for_finished_turn_replays_done(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    finished = AgentMessage(
        session_id=uuid.UUID(session_id), role="assistant", parts={}, status="complete"
    )
    db.add(finished)
    db.commit()

    with agent_client.stream(
        "GET", f"{AGENT_PREFIX}/sessions/{session_id}/events?message={finished.id}"
    ) as resp:
        body = "".join(chunk for chunk in resp.iter_text())
    assert body == "event: done\ndata: {}\n\n"


def test_events_for_streaming_row_without_buffer_ends_and_leaves_the_row(
    agent_client, db: Session
) -> None:
    """A streaming row with no buffer is a restart orphan the boot heal owns,
    so the stream just ends and the row is not touched."""
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    orphan = AgentMessage(
        session_id=uuid.UUID(session_id), role="assistant", parts={}, status="streaming"
    )
    db.add(orphan)
    db.commit()

    with agent_client.stream(
        "GET", f"{AGENT_PREFIX}/sessions/{session_id}/events?message={orphan.id}"
    ) as resp:
        body = "".join(chunk for chunk in resp.iter_text())
    assert body == "event: done\ndata: {}\n\n"

    db.refresh(orphan)
    assert orphan.status == "streaming"
    assert orphan.completed_at is None


def test_a_stranger_cannot_reach_someone_else_s_orphan(
    agent_client, other_user_client, db: Session
) -> None:
    """A stranger 404s outright and never touches the orphaned row."""
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    _put_in_project(db, session_id, instance_visible=True)
    orphan = AgentMessage(
        session_id=uuid.UUID(session_id), role="assistant", parts={}, status="streaming"
    )
    db.add(orphan)
    db.commit()
    db.refresh(orphan)

    r = other_user_client.get(
        f"{AGENT_PREFIX}/sessions/{session_id}/events?message={orphan.id}"
    )
    assert r.status_code == 404

    db.refresh(orphan)
    assert orphan.status == "streaming"


def test_events_cannot_tail_another_users_live_buffer(
    agent_client, other_user_client, app: FastAPI, db: Session, monkeypatch
) -> None:
    """A live buffer is keyed only by message id (process-global); the route
    must still reject subscribing to it through a session the caller does not
    own, even while the turn is actively streaming (not yet orphaned)."""
    project = _add_project(db, _caller(db))
    a_session_id = _create_session(agent_client, str(project.id))
    a_message = AgentMessage(
        session_id=uuid.UUID(a_session_id),
        role="assistant",
        parts={},
        status="streaming",
    )
    db.add(a_message)
    db.commit()
    db.refresh(a_message)

    class _StubBuffer:
        async def subscribe(self):
            return
            yield  # pragma: no cover - never reached, makes this an async generator

    def fake_get_buffer(message_id):
        return _StubBuffer() if message_id == a_message.id else None

    monkeypatch.setattr(app.state.turns, "get_buffer", fake_get_buffer)

    stranger = db.scalars(select(User).where(User.username != "system")).one()
    stranger_project = _add_project(db, stranger)
    b_session_id = other_user_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "b-chat", "project_id": str(stranger_project.id)},
    ).json()["id"]

    r = other_user_client.get(
        f"{AGENT_PREFIX}/sessions/{b_session_id}/events?message={a_message.id}"
    )
    assert r.status_code == 404

    db.refresh(a_message)
    assert a_message.status == "streaming", "must not touch another user's live turn"


def test_version_reports_agent_ready(agent_client) -> None:
    assert agent_client.get(f"{API_V1_PREFIX}/version/").json()["agent"] == "ready"


# --- back-channel run endpoints -------------------------------------------


def _add_backend(app: FastAPI, db: Session, name: str = "local") -> ComputeBackendRow:
    b = ComputeBackendRow(name=name, type=BackendType.SLURM_SSH)
    db.add(b)
    db.commit()
    app.state.backend_registry.register(b)
    return b


_WORKFLOW = "https://github.com/PyPSA/pypsa-eur"


def _mint_turn_with_project(
    db: Session, user: User, *, workflow_url: str | None = _WORKFLOW
) -> tuple[str, AgentSession, Project]:
    """A session in a workflow-pinned project with one turn, plus the turn's token."""
    project = Project(
        name="p",
        workflow_url=workflow_url,
    )
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.flush()
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return mint_turn_token(user.id, turn.id), session, project


def _mark_workflow_cloned(project: Project) -> None:
    """Drop the ``.git`` marker ``has_workflow`` checks for.

    Only the presence check needs satisfying here, not a real git repository.
    """
    project.workflow_sha = "a" * 40
    object_session(project).commit()
    mark_checkout(project_dir(project))


def _mock_client(
    monkeypatch, *, state: str = "exited", exit_code: int | None = 0
) -> Mock:
    """A compute backend for the wrapper flow to submit a run through.

    The wrapper flow resolves its backend from ``compute_backend_for``, so
    that is what this patches rather than the registry. Defaults to a
    terminal status so the flow returns as soon as it submits instead of
    entering its poll loop with an unconfigured ``status``. The backend is
    keyed by whatever job id the caller picks, so the response just echoes
    it back.
    """
    client = Mock()
    client.create.side_effect = lambda job_id, _spec, _keep: JobStatusResponse(
        job_id=job_id, state=state, exit_code=exit_code
    )
    # monitor polls status and tails both streams before finalize pulls and
    # writes the terminal, so all three need real responses from the mock.
    client.status.side_effect = lambda job_id, _wd: JobStatusResponse(
        job_id=job_id, state=state, exit_code=exit_code
    )
    client.tail.side_effect = lambda _job_id, _wd, stream, offset, limit=65536: (
        TailResponse(
            stream=stream, offset=offset, next_offset=offset, data="", exited=True
        )
    )
    client.collect.return_value = CollectResult()
    monkeypatch.setattr(run_flow, "compute_backend_for", lambda _backend: client)
    return client


def _submit_run(agent_client: TestClient, token: str, **body) -> httpx.Response:
    return agent_client.post(
        f"{AGENT_PREFIX}/runs",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
    )


def test_agent_run_happy_path(
    agent_client: TestClient, db: Session, monkeypatch
) -> None:
    """The row's id is the wrapper flow's own run id at response time; the
    submitted payload only lands once the flow itself submits, in the
    background."""
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    _mark_workflow_cloned(project)
    _add_backend(agent_client.app, db)
    client = _mock_client(monkeypatch)

    r = _submit_run(
        agent_client,
        token,
        configfile="config/test.yaml",
        targets=["results/net.nc", "logs/run.log"],
        snakemake_args=["--cores", "4"],
    )

    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "QUEUED"
    assert body["name"] == "config/test.yaml"
    run_id = uuid.UUID(body["run_id"])
    assert body["ref"] == f':run{{id="{run_id}"}}'

    run = None
    for _ in range(100):
        with new_session() as session_:
            run = session_.get(Run, run_id)
        if run is not None and run.status is RunStatus.COMPLETED:
            break
        time.sleep(0.05)

    assert run is not None
    assert run.status is RunStatus.COMPLETED
    # The backend is keyed by whatever job id the caller picks, so the
    # wrapper flow submits under the run's own id.
    assert client.create.call_args.args[0] == str(run_id)
    assert run.agent_session_id == session.id
    assert run.project_id == project.id
    assert run.snakemake_args == [
        "--cores",
        "4",
        "--",
        "results/net.nc",
        "logs/run.log",
    ]
    assert run.workflow == _WORKFLOW

    # The spec carries the project's resolved workdir (the backend executes
    # the checkout already there, so no workflow URL is sent).
    spec = client.create.call_args.args[1]
    assert spec.workdir_path == str(project_dir(project))
    assert spec.configfile == "config/test.yaml"
    # Targets fold into the tail of snakemake_args behind "--"; JobCreate has
    # no targets or local_path field for them to leak onto in the first place.
    assert spec.snakemake_args == [
        "--cores",
        "4",
        "--",
        "results/net.nc",
        "logs/run.log",
    ]


def test_agent_run_response_carries_an_armed_monitor(
    agent_client: TestClient, db: Session, monkeypatch
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    _mark_workflow_cloned(project)
    _add_backend(agent_client.app, db)
    _mock_client(monkeypatch)

    r = _submit_run(agent_client, token, configfile="config/test.yaml")

    assert r.status_code == 201, r.text
    body = r.json()
    monitor_id = uuid.UUID(body["monitor_id"])
    with new_session() as fresh:
        monitor = fresh.get(AgentMonitor, monitor_id)
        assert monitor is not None
        assert monitor.session_id == session.id
        assert monitor.subject_id == uuid.UUID(body["run_id"])
        assert monitor.kind == MonitorKind.RUN
        assert monitor.name == "config/test.yaml"
        assert monitor.state == MonitorState.ARMED


def test_agent_run_local_backend_dispatches_the_flow(
    agent_client: TestClient, db: Session
) -> None:
    """The local branch maps targets and links the session same as the HPC
    branch, but dispatches through dispatch onto the run-workflow-local
    flow instead of a ComputeBackend."""
    user = add_user(db, UserRole.ADMIN)
    origin = local_git_origin()
    token, session, project = _mint_turn_with_project(db, user, workflow_url=origin)
    _mark_workflow_cloned(project)
    local_backend = ComputeBackendRow(name="local", type=BackendType.LOCAL)
    db.add(local_backend)
    db.commit()
    agent_client.app.state.backend_registry.register(local_backend)

    r = _submit_run(
        agent_client,
        token,
        configfile="config/test.yaml",
        targets=["results/net.nc"],
        snakemake_args=["--cores", "4"],
    )

    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "QUEUED"
    assert body["name"] == "config/test.yaml"
    run_id = uuid.UUID(body["run_id"])

    run = db.get(Run, run_id)
    assert run.agent_session_id == session.id
    assert run.project_id == project.id
    assert run.workflow == origin
    # Targets fold into the tail of snakemake_args, same mapping as the HPC path.
    assert run.snakemake_args == ["--cores", "4", "--", "results/net.nc"]


def test_agent_run_without_pinned_workflow_is_409(
    agent_client: TestClient, db: Session, monkeypatch
) -> None:
    """Byte-identical to the human route's unpinned-project detail."""
    user = add_user(db, UserRole.ADMIN)
    token, _, _ = _mint_turn_with_project(db, user, workflow_url=None)
    _add_backend(agent_client.app, db)
    _mock_client(monkeypatch)

    r = _submit_run(agent_client, token, configfile="config/test.yaml")

    assert r.status_code == 409
    assert r.json()["code"] == ErrorCode.WORKFLOW_NOT_READY


def test_agent_run_pinned_without_a_clone_is_409(
    agent_client: TestClient, db: Session
) -> None:
    """Pinned but never cloned to disk is distinct from never pinned at all."""
    user = add_user(db, UserRole.ADMIN)
    token, _, _ = _mint_turn_with_project(db, user)
    _add_backend(agent_client.app, db)

    r = _submit_run(agent_client, token, configfile="config/test.yaml")

    assert r.status_code == 409
    assert r.json()["code"] == ErrorCode.WORKFLOW_NOT_READY


def test_agent_run_on_a_registered_project_runs_the_directory_in_place(
    agent_client: TestClient, db: Session, tmp_path: Path, monkeypatch
) -> None:
    """A registered project has no clone to key on, and needs no pinned workflow.

    On the local backend it runs through the local flow: the row records the
    directory as its workflow and never gets a job id."""
    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user, workflow_url=None)
    repo = local_git_origin()
    project.path = repo
    db.commit()
    local_backend = ComputeBackendRow(name="local", type=BackendType.LOCAL)
    db.add(local_backend)
    db.commit()
    agent_client.app.state.backend_registry.register(local_backend)

    r = _submit_run(agent_client, token, configfile="config/test.yaml")

    assert r.status_code == 201, r.text
    run = db.get(Run, uuid.UUID(r.json()["run_id"]))
    assert run.workflow == repo


def test_agent_run_on_a_registered_project_runs_on_a_remote_backend(
    agent_client: TestClient, db: Session, tmp_path: Path, monkeypatch
) -> None:
    """The checkout is pushed to the cluster and results pulled back into it."""
    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user, workflow_url=None)
    repo = tmp_path / "study"
    mark_checkout(repo)
    project.path = str(repo)
    db.commit()
    backend = _add_backend(agent_client.app, db, "remote")
    _mock_client(monkeypatch)

    r = _submit_run(agent_client, token, configfile="config/test.yaml")

    assert r.status_code == 201, r.text
    run = db.get(Run, uuid.UUID(r.json()["run_id"]))
    assert run.workflow == str(repo)
    assert run.backend_id == backend.id


def test_second_run_queues_instead_of_409(
    agent_client: TestClient, db: Session, monkeypatch
) -> None:
    """The keyed workdir serializes runs, so a second dispatch queues, not 409s."""
    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user)
    _mark_workflow_cloned(project)
    _add_backend(agent_client.app, db)
    _mock_client(monkeypatch)

    first = _submit_run(agent_client, token, configfile="a.yaml")
    assert first.status_code == 201

    _mock_client(monkeypatch)
    second = _submit_run(agent_client, token, configfile="b.yaml")
    assert second.status_code == 201


def test_agent_run_unknown_backend_is_403(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, _ = _mint_turn_with_project(db, user)
    _add_backend(agent_client.app, db)

    r = _submit_run(agent_client, token, configfile="a.yaml", backend="no-such")

    assert r.status_code == 403
    assert r.json()["detail"] == "You don't have access to the requested backend"


def test_agent_run_with_a_restricted_backend_is_403_for_a_non_allowlisted_member(
    agent_client: TestClient, db: Session
) -> None:
    """The back channel shares resolve_run_target, so a member picking a
    backend restricted to someone else 403s exactly like the human route. A
    second, unrestricted backend keeps ``available`` non-empty, so the
    request lands on the specific-backend 403 branch rather than the
    no-backends-at-all 503."""
    user = add_user(db)
    token, _, project = _mint_turn_with_project(db, user)
    _mark_workflow_cloned(project)
    backend = _add_backend(agent_client.app, db)
    _add_backend(agent_client.app, db, "other-backend")
    other = add_user(db)
    backend.allowlist_users.append(other)
    db.commit()

    r = _submit_run(agent_client, token, configfile="a.yaml", backend=backend.name)

    assert r.status_code == 403
    assert r.json()["detail"] == "You don't have access to the requested backend"


def test_agent_run_with_an_unrestricted_backend_succeeds_for_a_member(
    agent_client: TestClient, db: Session, monkeypatch
) -> None:
    user = add_user(db)
    token, _, project = _mint_turn_with_project(db, user)
    _mark_workflow_cloned(project)
    backend = _add_backend(agent_client.app, db)
    _mock_client(monkeypatch)

    r = _submit_run(agent_client, token, configfile="a.yaml", backend=backend.name)

    assert r.status_code == 201, r.text


def test_agent_run_ambiguous_backend_is_400(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, _ = _mint_turn_with_project(db, user)
    _add_backend(agent_client.app, db, "one")
    _add_backend(agent_client.app, db, "two")

    r = _submit_run(agent_client, token, configfile="a.yaml")

    assert r.status_code == 400
    assert (
        r.json()["detail"]
        == "A backend is required when multiple backends are available"
    )


def test_agent_run_picks_the_local_backend_when_ambiguous(
    agent_client: TestClient, db: Session
) -> None:
    """A run naming no backend lands on the local sentinel when it sits
    beside a configured cluster, instead of demanding a pick."""
    user = add_user(db, UserRole.ADMIN)
    origin = local_git_origin()
    token, _, project = _mint_turn_with_project(db, user, workflow_url=origin)
    _mark_workflow_cloned(project)
    local_backend = ComputeBackendRow(name="local", type=BackendType.LOCAL)
    db.add(local_backend)
    db.commit()
    agent_client.app.state.backend_registry.register(local_backend)
    _add_backend(agent_client.app, db, "cluster")

    r = _submit_run(agent_client, token, configfile="config/test.yaml")

    assert r.status_code == 201, r.text
    run = db.get(Run, uuid.UUID(r.json()["run_id"]))
    assert run.backend.type == BackendType.LOCAL


def test_agent_run_naming_a_backend_dispatches_onto_it(
    agent_client: TestClient, db: Session, monkeypatch
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user)
    _mark_workflow_cloned(project)
    local_backend = ComputeBackendRow(name="local", type=BackendType.LOCAL)
    db.add(local_backend)
    db.commit()
    agent_client.app.state.backend_registry.register(local_backend)
    cluster = _add_backend(agent_client.app, db, "zecm")
    _mock_client(monkeypatch)

    r = _submit_run(agent_client, token, configfile="a.yaml", backend="zecm")

    assert r.status_code == 201, r.text
    run = db.get(Run, uuid.UUID(r.json()["run_id"]))
    assert run.backend_id == cluster.id


def test_agent_run_without_backends_is_503(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, _ = _mint_turn_with_project(db, user)

    r = _submit_run(agent_client, token, configfile="a.yaml")

    assert r.status_code == 503
    assert r.json()["detail"] == "No execution backends available"


def test_agent_run_on_a_backend_with_no_registered_adapter_is_503(
    agent_client: TestClient, db: Session
) -> None:
    """An active slurm-ssh row added straight to the DB, bypassing the
    lifespan's ``BackendRegistry.load``, still lists and selects: the
    registry never saw it, the same gap a declared row would fall into if
    added after startup. The back channel must refuse it here too, before
    any run row lands, rather than letting it fail later inside the flow."""
    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user)
    _mark_workflow_cloned(project)
    backend = ComputeBackendRow(
        name="cluster", type=BackendType.SLURM_SSH, is_active=True
    )
    db.add(backend)
    db.commit()

    r = _submit_run(agent_client, token, configfile="a.yaml", backend="cluster")

    assert r.status_code == 503
    assert r.json()["detail"] == "Run backend is not available"
    assert db.scalar(select(Run).where(Run.backend_id == backend.id)) is None


def test_agent_run_requires_a_token(agent_client: TestClient) -> None:
    r = agent_client.post(
        f"{AGENT_PREFIX}/runs",
        json={"configfile": "a.yaml"},
        headers={"Authorization": "Bearer garbage"},
    )
    assert r.status_code == 401


def test_agent_run_status_reads_the_row(agent_client: TestClient, db: Session) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    backend = _add_backend(agent_client.app, db)
    run = Run(
        id=uuid.uuid4(),
        backend_id=backend.id,
        agent_session_id=session.id,
        project_id=project.id,
        workflow="x",
        configfile="config/a.yaml",
        status=RunStatus.RUNNING,
        jobs_finished=3,
        total_job_count=10,
    )
    db.add(run)
    db.commit()

    r = agent_client.get(
        f"{AGENT_PREFIX}/runs/{run.id}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200
    assert r.json() == {
        "run_id": str(run.id),
        "status": "RUNNING",
        "kind": "study",
        "exit_code": None,
        "jobs_finished": 3,
        "total_job_count": 10,
        "completed_at": None,
        "model": None,
        "submission": None,
        "scenarios": [],
        "verdict": None,
        "failed_scenarios": [],
        "configfile": "config/a.yaml",
        "scenarios_file": None,
        "shared_resources": None,
        "status_reason": None,
        "error": None,
        "failed_job": None,
        "staged_files": [],
        "failed_jobs": [],
        "running_jobs": [],
        "recent_jobs": [],
        "log_tail": None,
        "dispatched_by_session": True,
        "ref": f':run{{id="{run.id}"}}',
    }


def test_agent_run_status_of_a_failed_run_carries_the_log_tail(
    agent_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The diagnostician reads the same lines the resume message shows."""
    from pypsa_app.backend.services.agent import run_view as run_view_module

    monkeypatch.setattr(run_view_module, "log_tail", lambda run: "boom: rule x")
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    backend = _add_backend(agent_client.app, db)
    run = Run(
        id=uuid.uuid4(),
        backend_id=backend.id,
        agent_session_id=session.id,
        project_id=project.id,
        workflow="x",
        status=RunStatus.FAILED,
        exit_code=1,
    )
    db.add(run)
    db.commit()

    r = agent_client.get(
        f"{AGENT_PREFIX}/runs/{run.id}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200
    assert r.json()["log_tail"] == "boom: rule x"
    assert r.json()["scenarios"] == []


def test_agent_run_status_of_a_bundle_run_names_its_scenarios(
    agent_client: TestClient, db: Session
) -> None:
    """The results analyst reads every scenario of the run's submission with
    the network its manifest declares, as far as it exists on disk."""
    from pypsa_app.backend.kernel.workdir import (
        submission_dir,
        submission_file_relpath,
    )

    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    _mark_workflow_cloned(project)
    backend = _add_backend(agent_client.app, db)
    solved = project_dir(project) / "results" / "reference" / "networks" / "solved.nc"
    solved.parent.mkdir(parents=True, exist_ok=True)
    solved.write_bytes(b"nc")
    scenarios_file = submission_file_relpath(session.id, 1, "scenarios.yaml")
    submission_dir(project, session.id, 1).joinpath("manifest.json").write_text(
        json.dumps(
            {
                "model": "pypsa-eur",
                "scenarios_file": scenarios_file,
                "shared_resources": {
                    "policy": "base",
                    "exclude": ["costs_"],
                    "reason": "shared",
                    "unshared_keys": [],
                },
                "scenarios": [
                    {
                        "name": "reference",
                        "verify": [
                            {
                                "stage": "solved",
                                "path": "results/reference/networks/solved.nc",
                            }
                        ],
                        # The settlement's findings: only warn and fail
                        # lines reach the analyst, a pass is noise to it.
                        "findings": [
                            {"level": "pass", "code": "cap-binding", "msg": "ok"},
                            {
                                "level": "warn",
                                "code": "cap-not-binding",
                                "msg": "slack",
                            },
                        ],
                    },
                    {
                        "name": "tight",
                        "verify": [
                            {
                                "stage": "solved",
                                "path": "results/tight/networks/solved.nc",
                            }
                        ],
                    },
                ],
                "failed_scenarios": ["tight"],
                "verdict": None,
            }
        )
    )
    run = Run(
        id=uuid.uuid4(),
        backend_id=backend.id,
        project_id=project.id,
        agent_session_id=session.id,
        workflow="x",
        kind="bundle",
        configfile=submission_file_relpath(session.id, 1, "config.yaml"),
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()

    r = agent_client.get(
        f"{AGENT_PREFIX}/runs/{run.id}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200
    body = r.json()
    assert body["kind"] == "bundle"
    assert body["model"] == "pypsa-eur"
    assert body["submission"] == 1
    assert body["configfile"] == run.configfile
    assert body["scenarios_file"] == scenarios_file
    assert [
        (s["name"], s["network_path"], s["verdict"]) for s in body["scenarios"]
    ] == [
        ("reference", "results/reference/networks/solved.nc", None),
        ("tight", None, None),
    ]
    assert body["scenarios"][0]["findings"] == [
        {"level": "warn", "code": "cap-not-binding", "msg": "slack"}
    ]
    assert body["scenarios"][1]["findings"] == []
    assert body["verdict"] is None
    assert body["failed_scenarios"] == ["tight"]
    assert body["shared_resources"]["policy"] == "base"
    assert body["log_tail"] is None


def test_agent_run_status_lists_every_failed_job_capped(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    backend = _add_backend(agent_client.app, db)
    run = Run(
        id=uuid.uuid4(),
        backend_id=backend.id,
        agent_session_id=session.id,
        project_id=project.id,
        workflow="x",
        status=RunStatus.FAILED,
    )
    db.add(run)
    db.commit()
    traceback = (
        "x" * (STATUS_TRACEBACK_MAX_CHARS + 1000)
        + "\nFileExistsError: [Errno 17] File exists"
    )
    db.add_all(
        RunJob(
            run_id=run.id,
            snakemake_job_id=jobid,
            rule="base_network",
            wildcards={"clusters": 37},
            status=RunJobStatus.FAILED,
            error_message="FileExistsError: [Errno 17] File exists\nError in rule",
            traceback=traceback,
            log_path=f"logs/base_{jobid}.log",
            finished_at=datetime(2025, 1, 1, 10, 0, jobid),  # noqa: DTZ001
        )
        for jobid in range(25)
    )
    db.commit()

    r = agent_client.get(
        f"{AGENT_PREFIX}/runs/{run.id}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200
    body = r.json()
    assert body["failed_job"]["snakemake_job_id"] == 0
    failed = body["failed_jobs"]
    assert [job["snakemake_job_id"] for job in failed] == list(range(20))
    first = failed[0]
    assert first["rule"] == "base_network"
    assert first["wildcards"] == {"clusters": 37}
    assert first["error_message"].startswith("FileExistsError")
    assert first["log_path"] == "logs/base_0.log"
    assert len(first["traceback"]) == STATUS_TRACEBACK_MAX_CHARS
    assert first["traceback"].endswith("FileExistsError: [Errno 17] File exists")


def _add_run(
    db: Session, app: FastAPI, project: Project, session_id: uuid.UUID | None
) -> Run:
    run = Run(
        id=uuid.uuid4(),
        backend_id=_add_backend(app, db).id,
        agent_session_id=session_id,
        project_id=project.id,
        workflow="x",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()
    return run


def _get_run(client: TestClient, token: str, run: Run, **params: int) -> httpx.Response:
    return client.get(
        f"{AGENT_PREFIX}/runs/{run.id}",
        params=params,
        headers={"Authorization": f"Bearer {token}"},
    )


def test_agent_run_status_lists_running_jobs(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    run = _add_run(db, agent_client.app, project, session.id)
    started = datetime(2025, 1, 1, 10, 0, 0)  # noqa: DTZ001
    db.add_all(
        [
            RunJob(
                run_id=run.id,
                snakemake_job_id=2,
                rule="solve_network",
                wildcards={"clusters": 37},
                status=RunJobStatus.RUNNING,
                started_at=started,
            ),
            RunJob(
                run_id=run.id,
                snakemake_job_id=1,
                rule="base_network",
                status=RunJobStatus.RUNNING,
                started_at=started - timedelta(minutes=5),
            ),
            RunJob(run_id=run.id, snakemake_job_id=3, rule="queued_rule"),
        ]
    )
    db.commit()

    body = _get_run(agent_client, token, run).json()

    assert [j["rule"] for j in body["running_jobs"]] == [
        "base_network",
        "solve_network",
    ]
    job = body["running_jobs"][1]
    assert job["snakemake_job_id"] == 2
    assert job["wildcards"] == {"clusters": 37}
    assert job["status"] == "RUNNING"
    assert job["started_at"] == started.isoformat()
    assert body["recent_jobs"] == []
    assert body["dispatched_by_session"] is True


def test_agent_run_status_recent_jobs_capped_newest_first(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    run = _add_run(db, agent_client.app, project, session.id)
    db.add_all(
        RunJob(
            run_id=run.id,
            snakemake_job_id=jobid,
            rule="r",
            status=RunJobStatus.FAILED if jobid % 2 else RunJobStatus.COMPLETED,
            finished_at=datetime(2025, 1, 1, 10, 0, jobid),  # noqa: DTZ001
        )
        for jobid in range(15)
    )
    db.commit()

    body = _get_run(agent_client, token, run).json()

    assert [j["snakemake_job_id"] for j in body["recent_jobs"]] == list(
        range(14, 4, -1)
    )


def test_agent_run_status_log_tail(agent_client: TestClient, db: Session) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    run = _add_run(db, agent_client.app, project, session.id)

    assert _get_run(agent_client, token, run, log_lines=3).json()["log_tail"] == ""

    storage.append_console(run.id, "".join(f"line {i}\n" for i in range(10)))

    assert _get_run(agent_client, token, run).json()["log_tail"] is None
    tail = _get_run(agent_client, token, run, log_lines=3).json()["log_tail"]
    assert tail.splitlines() == ["line 7", "line 8", "line 9"]


def test_agent_run_status_reads_a_ui_started_run(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user)
    run = _add_run(db, agent_client.app, project, None)

    r = _get_run(agent_client, token, run)

    assert r.status_code == 200
    assert r.json()["dispatched_by_session"] is False


def test_agent_run_status_reads_another_sessions_run_on_the_project(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user)
    other = AgentSession(user_id=user.id, project_id=project.id)
    db.add(other)
    db.commit()
    run = _add_run(db, agent_client.app, project, other.id)

    r = _get_run(agent_client, token, run)

    assert r.status_code == 200
    assert r.json()["dispatched_by_session"] is False


def test_agent_run_status_of_another_project_is_404(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, _ = _mint_turn_with_project(db, user)
    _other_token, other_session, other_project = _mint_turn_with_project(db, user)
    run = _add_run(db, agent_client.app, other_project, other_session.id)

    r = _get_run(agent_client, token, run)

    assert r.status_code == 404
    assert r.json()["detail"] == "Run not found"
    assert _get_run(agent_client, token, run).json() == (
        agent_client.get(
            f"{AGENT_PREFIX}/runs/{uuid.uuid4()}",
            headers={"Authorization": f"Bearer {token}"},
        ).json()
    )


def test_agent_run_status_rejects_oversized_log_lines(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    run = _add_run(db, agent_client.app, project, session.id)

    assert _get_run(agent_client, token, run, log_lines=201).status_code == 422


def test_agent_run_status_requires_a_token(agent_client: TestClient) -> None:
    r = agent_client.get(
        f"{AGENT_PREFIX}/runs/{uuid.uuid4()}",
        headers={"Authorization": "Bearer garbage"},
    )
    assert r.status_code == 401


# --- back-channel promote --------------------------------------------------


def test_agent_promote_creates_network_with_provenance(
    agent_client: TestClient, db: Session, nc_file: Path
) -> None:

    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    backend = _add_backend(agent_client.app, db)
    run = Run(
        id=uuid.uuid4(),
        backend_id=backend.id,
        agent_session_id=session.id,
        project_id=project.id,
        workflow="x",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()
    dest = project_dir(project) / "results" / "net.nc"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(nc_file.read_bytes())

    r = agent_client.post(
        f"{AGENT_PREFIX}/networks/promote",
        json={"path": "results/net.nc", "run_id": str(run.id)},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 201, r.text
    body = r.json()
    network = db.get(Network, uuid.UUID(body["network_id"]))
    assert network is not None
    assert network.project_id == project.id
    assert network.source_run_id == run.id
    assert body["ref"] == f':network{{id="{network.id}"}}'
    assert body["rename_note"] is None


def test_agent_promote_tells_the_model_which_names_were_suffixed(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session, project = _mint_turn_with_project(db, user)
    clashing_network_file(project_dir(project) / "results" / "eur.nc")

    r = agent_client.post(
        f"{AGENT_PREFIX}/networks/promote",
        json={"path": "results/eur.nc"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 201, r.text
    assert r.json()["rename_note"] == (
        "3 clashing names were suffixed with their component type: "
        "Link 1, Load 1, Store 1."
    )


def _live_run_get(client: TestClient, token: str) -> httpx.Response:
    return client.get(
        f"{AGENT_PREFIX}/workdir/live-run",
        headers={"Authorization": f"Bearer {token}"},
    )


def test_agent_live_run_is_null_when_idle(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, _ = _mint_turn_with_project(db, user)

    r = _live_run_get(agent_client, token)

    assert r.status_code == 200
    assert r.json() == {
        "run_id": None,
        "status": None,
        "name": None,
        "cancellable": False,
    }


def test_agent_live_run_reports_an_own_dispatch_as_cancellable(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    run = _add_run(db, agent_client.app, project, session.id)

    r = _live_run_get(agent_client, token)

    assert r.json() == {
        "run_id": str(run.id),
        "status": "RUNNING",
        "name": "x",
        "cancellable": True,
    }


def test_agent_live_run_reports_a_ui_run_as_not_cancellable(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user)
    run = _add_run(db, agent_client.app, project, None)

    r = _live_run_get(agent_client, token)

    assert r.json()["run_id"] == str(run.id)
    assert r.json()["cancellable"] is False


def test_agent_promote_is_409_while_a_run_is_live(
    agent_client: TestClient, db: Session, nc_file: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user)
    run = _add_run(db, agent_client.app, project, None)
    dest = project_dir(project) / "results" / "net.nc"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(nc_file.read_bytes())

    r = agent_client.post(
        f"{AGENT_PREFIX}/networks/promote",
        json={"path": "results/net.nc"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 409, r.text
    assert r.json()["code"] == "run_in_progress"
    assert r.json()["run_id"] == str(run.id)


def _promote_with_run(
    agent_client: TestClient, db: Session, nc_file: Path, kind: str
) -> AgentSession:
    """Promote a network from a run of `kind` in a session that has loaded study."""
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    session.skills = ["study"]
    backend = _add_backend(agent_client.app, db)
    run = Run(
        id=uuid.uuid4(),
        backend_id=backend.id,
        agent_session_id=session.id,
        project_id=project.id,
        workflow="x",
        kind=kind,
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()
    dest = project_dir(project) / "results" / "net.nc"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(nc_file.read_bytes())

    r = agent_client.post(
        f"{AGENT_PREFIX}/networks/promote",
        json={"path": "results/net.nc", "run_id": str(run.id)},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 201, r.text
    db.expire_all()
    return db.get(AgentSession, session.id)


def test_agent_promote_of_a_bundle_run_closes_the_study(
    agent_client: TestClient, db: Session, nc_file: Path
) -> None:
    session = _promote_with_run(agent_client, db, nc_file, "bundle")

    assert session.skills == []
    open_spec(
        db,
        session,
        AgentMessage(session_id=session.id, role="user", parts={}, status="completed"),
        prompt="next",
        message_id=uuid.uuid4(),
    )
    db.expire_all()
    assert db.get(AgentSession, session.id).skills == []


def test_agent_promote_of_a_plain_run_keeps_the_study(
    agent_client: TestClient, db: Session, nc_file: Path
) -> None:
    session = _promote_with_run(agent_client, db, nc_file, "study")

    assert session.skills == ["study"]


# --- owner-facing artifact routes -------------------------------------------


def _session_with_project(db: Session, user: User) -> tuple[str, Project]:
    """A session in a fresh project owned by user, its clone marker set."""
    project = _add_project(db, user)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    create_session_dir(project, session.id)
    ensure_specs(session)
    _mark_workflow_cloned(project)
    return str(session.id), project


def test_owner_artifact_report_md_is_no_artifact(
    agent_client: TestClient, db: Session
) -> None:
    session_id, _project = _session_with_project(db, _caller(db))

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/artifacts/report.md")

    assert r.status_code == 404


def test_owner_artifact_reads_back_exact_written_content(
    agent_client: TestClient, db: Session
) -> None:
    session_id, _project = _session_with_project(db, _caller(db))
    session = db.get(AgentSession, uuid.UUID(session_id))
    assert session is not None
    write_artifact(session, "specs.yaml", "schema_version: '1'\nkeys: {}\n")

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/artifacts/specs.yaml")

    assert r.status_code == 200
    assert r.json() == {
        "name": "specs.yaml",
        "content": "schema_version: '1'\nkeys: {}\n",
    }


def test_owner_artifact_bundle_yaml_absent_is_404(
    agent_client: TestClient, db: Session
) -> None:
    session_id, _project = _session_with_project(db, _caller(db))

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/artifacts/bundle.yaml")

    assert r.status_code == 404


def test_owner_artifact_unknown_name_is_404(
    agent_client: TestClient, db: Session
) -> None:
    session_id, _project = _session_with_project(db, _caller(db))

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/artifacts/notes.txt")

    assert r.status_code == 404


def test_a_strangers_artifact_read_is_404(
    agent_client: TestClient, other_user_client: TestClient, db: Session
) -> None:
    session_id, _project = _session_with_project(db, _caller(db))

    r = other_user_client.get(
        f"{AGENT_PREFIX}/sessions/{session_id}/artifacts/specs.yaml"
    )

    assert r.status_code == 404


def test_owner_artifact_check_reports_the_specs_verdict_and_passed(
    agent_client: TestClient, db: Session
) -> None:
    session_id, _project = _session_with_project(db, _caller(db))

    r = agent_client.get(
        f"{AGENT_PREFIX}/sessions/{session_id}/artifacts/check",
        params={"stage": "scoping"},
    )

    assert r.status_code == 200
    body = r.json()
    assert body["stage"] == "scoping"
    assert body["run_prefixes"] == []
    assert isinstance(body["passed"], bool)
    assert set(body) == {"stage", "run_prefixes", "specs", "passed"}


def test_artifact_check_bad_stage_is_422(agent_client: TestClient, db: Session) -> None:
    session_id, _project = _session_with_project(db, _caller(db))

    r = agent_client.get(
        f"{AGENT_PREFIX}/sessions/{session_id}/artifacts/check",
        params={"stage": "nope"},
    )

    assert r.status_code == 422


def test_a_strangers_artifact_check_is_404(
    agent_client: TestClient, other_user_client: TestClient, db: Session
) -> None:
    session_id, _project = _session_with_project(db, _caller(db))

    r = other_user_client.get(
        f"{AGENT_PREFIX}/sessions/{session_id}/artifacts/check",
    )

    assert r.status_code == 404


def test_peek_artifact_leaves_a_fresh_session_dir_without_a_bundle(
    db: Session,
) -> None:
    """The observer route never scaffolds and leaves no trace."""
    session_id, project = _session_with_project(db, _caller(db))
    session = db.get(AgentSession, uuid.UUID(session_id))
    assert session is not None

    with pytest.raises(ArtifactNotFoundError):
        peek_artifact(session, "bundle.yaml")

    assert not (session_dir(project, uuid.UUID(session_id)) / "bundle.yaml").is_file()


# --- back-channel workflow ------------------------------------------------


@pytest.fixture
def local_agent_client(
    app_factory, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> TestClient:
    """A local-mode agent app so queue_task runs the clone eagerly in-process.

    Patches ``workdir_git.clone_repo`` to materialize a real, throwaway git repo
    in place: a real network clone is out of scope here, and the ``workflow``
    on the request is whatever the caller passed regardless of what actually
    lands on disk.
    """
    import subprocess

    from pypsa_app.backend.services.projects import workflow as workflow_module

    def _fake_clone(_url: str, dest: Path, _ref: str | None = None) -> None:
        dest.mkdir(parents=True, exist_ok=True)

        def g(*a: str) -> str:
            return subprocess.run(
                ["git", *a],
                cwd=dest,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        g("init", "-b", "main")
        g(
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "--allow-empty",
            "-m",
            "i",
        )
        (dest / ".git" / "info" / "exclude").write_text(".pypsa-app/\n")

    monkeypatch.setattr(workflow_module.workdir_git, "clone_repo", _fake_clone)
    app = app_factory(
        (agent_router, AGENT_PREFIX),
        mode="local",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        projects_root=str(tmp_path / "projects"),
    )
    return TestClient(app)


def _wait_workflow_ready(agent_client: TestClient, token: str) -> dict:
    for _ in range(100):
        r = agent_client.get(
            f"{AGENT_PREFIX}/workflow",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        if body["status"] == "ready" and body["workflow_sha"]:
            return body
        time.sleep(0.05)
    raise AssertionError("workflow never became ready")


def test_agent_workflow_creates_then_reports_ready(
    local_agent_client: TestClient, monkeypatch
) -> None:
    with new_session() as db:
        user = add_user(db, UserRole.ADMIN)
        # Unpinned: nothing routes the clone to project.workflow_url anymore,
        # a None body resolves the app's own default instead.
        token, _, _ = _mint_turn_with_project(db, user, workflow_url=None)

    r = local_agent_client.post(
        f"{AGENT_PREFIX}/workflow",
        json={"workflow": None, "ref": None},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "pending"
    assert r.json()["task_id"]

    status = _wait_workflow_ready(local_agent_client, token)
    assert status["workflow_url"] == default_workflow_url()
    assert status["status"] == "ready"


def test_agent_workflow_second_create_is_409(local_agent_client: TestClient) -> None:
    with new_session() as db:
        user = add_user(db, UserRole.ADMIN)
        token, _, _ = _mint_turn_with_project(db, user)

    local_agent_client.post(
        f"{AGENT_PREFIX}/workflow",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )
    _wait_workflow_ready(local_agent_client, token)

    r = local_agent_client.post(
        f"{AGENT_PREFIX}/workflow",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 409, r.text
    assert r.json()["code"] == ErrorCode.WORKFLOW_READY


def test_agent_workflow_on_a_registered_project_is_409(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    """A registered project runs its own checkout in place; the back channel
    must refuse a clone into it just like the human route does."""
    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user, workflow_url=None)
    project.path = str(tmp_path / "checkout")
    db.commit()

    r = agent_client.post(
        f"{AGENT_PREFIX}/workflow",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 409, r.text
    assert "own checkout" in r.json()["detail"]


def test_agent_workflow_without_selection_falls_back_to_the_default_workflow(
    agent_client: TestClient,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user, workflow_url=None)

    calls: list[dict] = []

    async def fake_queue_task(flow, *, owner, db, **kwargs):
        calls.append(kwargs)
        return TaskQueuedResponse(task_id=str(uuid.uuid4()), status_url="/fake")

    monkeypatch.setattr(agent_workflow_module, "queue_task", fake_queue_task)

    r = agent_client.post(
        f"{AGENT_PREFIX}/workflow",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "pending"
    assert calls == [
        {
            "label": "Workflow clone",
            "tags": [WORKFLOW_CLONE_TAG, project_tag(project.id)],
            "project_id": str(project.id),
            "url": default_workflow_url(),
            "ref": CATALOG["pypsa-eur"].pinned_ref,
        }
    ]
    # Nothing lands on the row until an actual clone completes (the stub
    # above never runs the flow), so the project stays unpinned meanwhile.
    db.refresh(project)
    assert project.workflow_url is None


@pytest.mark.prefect
def test_agent_workflow_post_while_cloning_is_a_conflict(
    agent_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, _ = _mint_turn_with_project(db, user, workflow_url=None)

    started = threading.Event()
    release = threading.Event()

    def slow_clone(**_kwargs: object) -> str:
        started.set()
        release.wait(timeout=10)
        return "deadbeef"

    monkeypatch.setattr(flows_module, "clone_workflow", slow_clone)

    try:
        first = agent_client.post(
            f"{AGENT_PREFIX}/workflow",
            json={"workflow": "https://example.com/study.git"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert first.status_code == 200, first.text
        assert started.wait(timeout=10)

        second = agent_client.post(
            f"{AGENT_PREFIX}/workflow",
            json={"workflow": "https://example.com/study.git"},
            headers={"Authorization": f"Bearer {token}"},
        )
    finally:
        release.set()

    assert second.status_code == 409, second.text
    assert second.json()["code"] == ErrorCode.WORKFLOW_NOT_READY


def test_agent_workflow_queue_task_failure_is_a_500_with_nothing_persisted(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user, workflow_url=None)

    async def boom_queue_task(flow, *, owner, db, **kwargs):
        msg = "submission failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(agent_workflow_module, "queue_task", boom_queue_task)
    client = TestClient(app, raise_server_exceptions=False)

    res = client.post(
        f"{AGENT_PREFIX}/workflow",
        json={"workflow": "https://example.invalid/study.git"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 500, res.text

    db.refresh(project)
    assert project.workflow_url is None

    status = client.get(
        f"{AGENT_PREFIX}/workflow", headers={"Authorization": f"Bearer {token}"}
    )
    assert status.json()["status"] == "absent"


@pytest.mark.prefect
async def test_agent_workflow_get_matches_the_project_route(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The back channel and the project route read the same service, so a
    failed workflow reports identically through both."""
    from prefect import flow
    from prefect.client.orchestration import get_client

    from pypsa_app.backend.schemas.task import TaskStatusResponse
    from pypsa_app.backend.tasks import dispatch as dispatch_module

    app.include_router(projects_router, prefix="/projects")
    client = TestClient(app)
    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user, workflow_url=None)

    @flow
    def _noop_clone() -> None:  # pragma: no cover, never actually run
        pass

    async with get_client() as prefect_client:
        await prefect_client.create_flow_run(
            _noop_clone, tags=[WORKFLOW_CLONE_TAG, project_tag(project.id)]
        )

    async def _fake_status(task_id: str, _flow_run: object) -> TaskStatusResponse:
        return TaskStatusResponse(
            task_id=task_id,
            state="SUCCESS",
            result={"status": "error", "error": "repository not found"},
        )

    monkeypatch.setattr(dispatch_module, "status_from_flow_run", _fake_status)

    agent_res = client.get(
        f"{AGENT_PREFIX}/workflow", headers={"Authorization": f"Bearer {token}"}
    )
    project_res = client.get(f"/projects/{project.id}/workflow")

    assert agent_res.status_code == 200, agent_res.text
    assert project_res.status_code == 200, project_res.text
    assert agent_res.json()["status"] == project_res.json()["status"] == "failed"
    assert (
        agent_res.json()["error"]
        == project_res.json()["error"]
        == "repository not found"
    )


def test_agent_workflow_response_carries_an_armed_task_monitor(
    agent_client: TestClient,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, _project = _mint_turn_with_project(db, user, workflow_url=None)
    fake_task_id = str(uuid.uuid4())

    async def fake_queue_task(flow, *, owner, db, **kwargs):
        return TaskQueuedResponse(task_id=fake_task_id, status_url="/fake")

    monkeypatch.setattr(agent_workflow_module, "queue_task", fake_queue_task)

    r = agent_client.post(
        f"{AGENT_PREFIX}/workflow",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200, r.text
    monitor_id = uuid.UUID(r.json()["monitor_id"])
    with new_session() as fresh:
        monitor = fresh.get(AgentMonitor, monitor_id)
        assert monitor is not None
        assert monitor.session_id == session.id
        assert monitor.subject_id == uuid.UUID(fake_task_id)
        assert monitor.kind == MonitorKind.TASK
        assert monitor.name == "workflow clone"
        assert monitor.state == MonitorState.ARMED
        assert monitor.deadline is not None


def test_agent_promote_run_from_another_project_is_422(
    agent_client: TestClient, db: Session, nc_file: Path
) -> None:

    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user)
    _, _, other_project = _mint_turn_with_project(db, user)
    backend = _add_backend(agent_client.app, db)
    foreign_run = Run(
        id=uuid.uuid4(),
        backend_id=backend.id,
        project_id=other_project.id,
        workflow="x",
        status=RunStatus.COMPLETED,
    )
    db.add(foreign_run)
    db.commit()
    dest = project_dir(project) / "results" / "net.nc"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(nc_file.read_bytes())

    r = agent_client.post(
        f"{AGENT_PREFIX}/networks/promote",
        json={"path": "results/net.nc", "run_id": str(foreign_run.id)},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422


# --- owner-facing knowledge documents ---------------------------------------


KNOWLEDGE_FIXTURES = Path(__file__).parent / "fixtures" / "knowledge"


def test_owner_reads_a_knowledge_card_the_session_consulted(
    agent_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module, "KNOWLEDGE_ROOT", KNOWLEDGE_FIXTURES)
    session_id, _project = _session_with_project(db, _caller(db))

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/knowledge/topics/alpha")

    assert r.status_code == 200
    body = r.json()
    assert body["kind"] == "knowledge"
    assert body["title"] == "Onshore wind expansion"
    assert "Land eligibility is a documented assumption" in body["content"]


def test_policy_filters_travel_as_query_parameters(
    agent_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module, "KNOWLEDGE_ROOT", KNOWLEDGE_FIXTURES)
    session_id, _project = _session_with_project(db, _caller(db))

    r = agent_client.get(
        f"{AGENT_PREFIX}/sessions/{session_id}/knowledge/policy/DE/targets",
        params={"year": 2030, "technology": "wind_offshore"},
    )

    assert r.status_code == 200
    assert "year: 2030" in r.json()["content"]


def test_instructions_of_a_project_session_carry_the_interview_method(
    agent_client: TestClient, db: Session
) -> None:
    session_id, project = _session_with_project(db, _caller(db))
    _activate_study(db, session_id)

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/knowledge/instructions")

    assert r.status_code == 200
    assert r.json()["source"] == "src/agent/context/agents/bob.md"
    content = r.json()["content"]
    assert f"This session works in {project_dir(project)}" in content
    assert "A project session runs as a structured interview." in content


def test_a_session_outside_the_study_shows_bobs_instructions_and_tools(
    agent_client: TestClient, db: Session
) -> None:
    """No skill in effect: the Context tab shows Bob's text, the landing
    block and his tools, none of the study's."""
    session_id, _project = _session_with_project(db, _caller(db))

    doc = agent_client.get(
        f"{AGENT_PREFIX}/sessions/{session_id}/knowledge/instructions"
    )
    tools = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/tools")

    assert doc.status_code == 200
    assert doc.json()["source"] == "src/agent/context/agents/bob.md"
    content = doc.json()["content"]
    assert "You are Bob" in content
    assert LANDING_HEADING in content
    assert "no keys settled yet" in content
    assert STATE_EMPTY in content
    assert "A project session runs as a structured interview." not in content
    assert tools.status_code == 200
    names = {t["name"] for t in tools.json()}
    assert {
        "load_skill",
        "list_networks",
        "scope_question",
        "research_policy",
        "list_workflow_configs",
        "clone_workflow",
        "workflow_status",
        "plot_network",
        "read_report",
        "save_report",
        "edit_report",
    } <= names
    assert names.isdisjoint(
        {"read_artifact", "check_specs", "submit_bundle", "diagnose_run"}
    )


def test_unknown_knowledge_document_is_404(
    agent_client: TestClient, db: Session
) -> None:
    session_id = _create_session(agent_client, _new_project_id(db))

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/knowledge/nothing/here")

    assert r.status_code == 404


def test_a_strangers_knowledge_document_is_404(
    agent_client: TestClient, other_user_client: TestClient, db: Session
) -> None:
    session_id, _project = _session_with_project(db, _caller(db))

    r = other_user_client.get(
        f"{AGENT_PREFIX}/sessions/{session_id}/knowledge/instructions"
    )

    assert r.status_code == 404


def _activate_study(db: Session, session_id: str) -> None:
    """Record the study skill as loaded, so the study's toolsets and
    instructions are in effect for the session."""
    session = db.get(AgentSession, uuid.UUID(session_id))
    session.skills = ["study"]
    db.commit()


def test_a_fresh_project_session_hands_the_model_the_scoping_toolset(
    agent_client: TestClient, db: Session
) -> None:
    """No specs yet, so the session is at scoping: no plot, bundle or exec tools."""
    session_id, _project = _session_with_project(db, _caller(db))
    _activate_study(db, session_id)

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/tools")

    assert r.status_code == 200
    names = {t["name"] for t in r.json()}
    assert {
        "scope_question",
        "research_policy",
        "read_artifact",
        "check_specs",
        "edit_report",
    } <= names
    assert {
        "analyse_results",
        "submit_bundle",
        "run_shell",
    }.isdisjoint(names)
    assert all(isinstance(t["parameters"], dict) for t in r.json())


def test_a_settled_specs_moves_the_session_to_the_pre_bundle_toolset(
    agent_client: TestClient, db: Session
) -> None:
    from pypsa_app.backend.kernel.workdir import create_session_dir
    from tests.test_referee_specs import GOOD_SPECS

    session_id, project = _session_with_project(db, _caller(db))
    _activate_study(db, session_id)
    sdir = create_session_dir(project, uuid.UUID(session_id))
    (sdir / "specs.yaml").write_text(GOOD_SPECS)

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/tools")
    doc = agent_client.get(
        f"{AGENT_PREFIX}/sessions/{session_id}/knowledge/instructions"
    )

    names = {t["name"] for t in r.json()}
    assert "submit_bundle" in names
    assert "analyse_results" not in names
    assert "run_shell" not in names
    assert "Stage: pre-bundle." in doc.json()["content"]


def test_a_session_lists_its_subagents_with_their_tools(
    agent_client: TestClient, db: Session
) -> None:
    session_id = _create_session(agent_client, _new_project_id(db))

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/subagents")

    assert r.status_code == 200
    assert [s["name"] for s in r.json()] == [
        "scoper",
        "policy_researcher",
        "diagnostician",
        "results_analyst",
        "network_analyst",
        "runner",
        "assumptions_planner",
    ]
    assert [t["name"] for t in r.json()[3]["tools"]] == [
        "get_scenarios",
        "run_python",
        "write_file",
        "draw_figure",
        "attach_figure",
    ]


def test_a_strangers_subagents_are_404(
    agent_client: TestClient, other_user_client: TestClient, db: Session
) -> None:
    session_id, _project = _session_with_project(db, _caller(db))

    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/subagents")

    assert r.status_code == 404


def test_a_session_without_a_project_lacks_the_exec_tools(
    agent_client: TestClient, db: Session
) -> None:
    session_id = _create_session(agent_client, _new_project_id(db))

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/tools")

    assert r.status_code == 200
    names = {t["name"] for t in r.json()}
    assert "run_shell" not in names
    assert "analyse_results" not in names


def test_agent_run_status_carries_status_reason_error_and_failed_job(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    backend = _add_backend(agent_client.app, db)
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        backend_id=backend.id,
        agent_session_id=session.id,
        workflow="x",
        status=RunStatus.FAILED,
        error="solve_network failed",
        status_reason="The run exceeded the maximum allowed duration and was stopped",
    )
    db.add(run)
    db.commit()
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="solve_network",
            status=RunJobStatus.FAILED,
            error_message="boom",
        )
    )
    db.commit()

    r = agent_client.get(
        f"{AGENT_PREFIX}/runs/{run.id}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200
    body = r.json()
    assert body["status_reason"] == (
        "The run exceeded the maximum allowed duration and was stopped"
    )
    assert body["error"] == "solve_network failed"
    assert body["failed_job"]["snakemake_job_id"] == 1
    assert body["failed_job"]["rule"] == "solve_network"
    assert body["failed_job"]["error_message"] == "boom"


# --- network analysis back channel ------------------------------------------


def _network_in(
    db: Session, project: Project, make_record, tmp_path: Path, name: str = "raw"
) -> Network:
    """A network of `project` with a real record on disk."""
    return add_network(
        db, project, name=name, record_path=str(make_record(tmp_path / f"{name}-rec"))
    )


def test_agent_networks_list_the_landing_summary(
    agent_client: TestClient, db: Session, make_record, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session, project = _mint_turn_with_project(db, user)
    network = _network_in(db, project, make_record, tmp_path)
    add_network(db, project, name="gone")

    r = agent_client.get(
        f"{AGENT_PREFIX}/networks", headers={"Authorization": f"Bearer {token}"}
    )

    assert r.status_code == 200, r.text
    by_name = {row["name"]: row for row in r.json()}
    assert by_name["raw"]["id"] == str(network.id)
    assert by_name["raw"]["solved"] is False
    assert by_name["raw"]["source_run_id"] is None
    assert by_name["raw"]["record_missing"] is False
    assert by_name["gone"]["record_missing"] is True


def test_agent_network_statistics_answer_per_key_and_refuse_a_resample_without_time(
    agent_client: TestClient, db: Session, make_record, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session, project = _mint_turn_with_project(db, user)
    network = _network_in(db, project, make_record, tmp_path)

    r = agent_client.post(
        f"{AGENT_PREFIX}/networks/statistics",
        json={
            "network_ids": [str(network.id)],
            "specs": [
                {"key": "cap", "statistic": "installed_capacity"},
                {"key": "bad", "statistic": "installed_capacity", "resample": "3h"},
            ],
        },
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200, r.text
    results = r.json()["results"]
    assert "ok" in results["cap"]
    assert set(results["cap"]["ok"]) >= {"index", "columns", "data"}
    assert "no time axis" in results["bad"]["error"]


def test_agent_network_statistics_of_another_projects_network_is_404(
    agent_client: TestClient, db: Session, make_record, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session, _project = _mint_turn_with_project(db, user)
    other = _add_project(db, user)
    foreign = _network_in(db, other, make_record, tmp_path, name="theirs")

    r = agent_client.post(
        f"{AGENT_PREFIX}/networks/statistics",
        json={
            "network_ids": [str(foreign.id)],
            "specs": [{"key": "cap", "statistic": "installed_capacity"}],
        },
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 404


def test_agent_network_figure_is_drawn_from_the_record(
    agent_client: TestClient, db: Session, make_record, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    network = _network_in(db, project, make_record, tmp_path)

    r = agent_client.post(
        f"{AGENT_PREFIX}/networks/{network.id}/figures",
        json={
            "kind": "capacity_bars",
            "name": "net-capacity",
            "title": "Installed capacity",
            "caption": "raw: installed",
        },
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 201, r.text
    body = r.json()
    assert body["kind"] == "capacity_bars"
    assert body["anchor"] == "net-capacity"
    assert body["title"] == "Installed capacity"
    assert body["project_id"] == str(project.id)
    assert body["directive"] == f'::figure{{id="{body["figure_id"]}"}}'
    assert body["summary"]["brownfield_gw"] == {"wind": 0.005}
    # The chart is a project figure bundle: no script, the anchor and the
    # source network on its meta, owned by this session.
    bundle = read_bundle(project, body["figure_id"])
    assert bundle.script == ""
    assert bundle.meta.regenerable is False
    assert bundle.meta.anchor == "net-capacity"
    assert bundle.meta.kind == "capacity_bars"
    assert bundle.meta.networks == [network.id]
    assert bundle.meta.session_id == session.id
    assert (project_figure_dir(project, body["figure_id"]) / "figure.json").is_file()


def test_agent_network_figure_needing_results_is_refused_unsolved(
    agent_client: TestClient, db: Session, make_record, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session, project = _mint_turn_with_project(db, user)
    network = _network_in(db, project, make_record, tmp_path)

    r = agent_client.post(
        f"{AGENT_PREFIX}/networks/{network.id}/figures",
        json={"kind": "energy_flows", "name": "net-energy-flows", "title": "Flows"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422
    assert "not solved" in r.json()["detail"]


def test_agent_network_figure_refuses_a_parameter_the_kind_does_not_read(
    agent_client: TestClient, db: Session, make_record, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session, project = _mint_turn_with_project(db, user)
    network = _network_in(db, project, make_record, tmp_path)
    headers = {"Authorization": f"Bearer {token}"}
    base = {"kind": "conversion_graph", "name": "net-structure", "title": "Graph"}

    scoped = agent_client.post(
        f"{AGENT_PREFIX}/networks/{network.id}/figures",
        json={**base, "bus_carrier": "gas"},
        headers=headers,
    )
    resampled = agent_client.post(
        f"{AGENT_PREFIX}/networks/{network.id}/figures",
        json={**base, "resample": "D"},
        headers=headers,
    )

    assert scoped.status_code == 422
    assert scoped.json()["detail"] == (
        "conversion_graph takes no bus_carrier; the capacity kinds and the "
        "dispatch read it, energy_flows scopes to it"
    )
    assert resampled.status_code == 422
    assert resampled.json()["detail"] == (
        "conversion_graph takes no resample; the dispatch does"
    )


def test_agent_network_figure_of_an_unknown_network_is_404(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session, _project = _mint_turn_with_project(db, user)

    r = agent_client.post(
        f"{AGENT_PREFIX}/networks/{uuid.uuid4()}/figures",
        json={"kind": "conversion_graph", "name": "net-structure", "title": "S"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 404


def _compare(
    agent_client: TestClient, token: str, ids: list[str], **body: object
) -> httpx.Response:
    return agent_client.post(
        f"{AGENT_PREFIX}/networks/figures/compare",
        json={
            "network_ids": ids,
            "kind": "capacity_compare",
            "name": "net-capacity",
            "title": "Capacity by network",
            **body,
        },
        headers={"Authorization": f"Bearer {token}"},
    )


def test_agent_network_comparison_lines_up_two_networks(
    agent_client: TestClient, db: Session, make_record, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    base = _network_in(db, project, make_record, tmp_path)
    other = _network_in(db, project, make_record, tmp_path, name="other")

    r = _compare(
        agent_client, token, [str(base.id), str(other.id)], caption="raw vs other"
    )

    assert r.status_code == 201, r.text
    body = r.json()
    assert body["kind"] == "capacity_compare"
    assert body["anchor"] == "net-capacity"
    assert body["directive"] == f'::figure{{id="{body["figure_id"]}"}}'
    assert [n["label"] for n in body["networks"]] == ["raw", "other"]
    assert body["summary"]["reference"] == "raw"
    assert body["summary"]["totals_gw"] == {"raw": 0.005, "other": 0.005}
    bundle = read_bundle(project, body["figure_id"])
    assert bundle.meta.networks == [base.id, other.id]
    assert bundle.meta.session_id == session.id


def test_agent_network_comparison_tells_two_networks_of_one_name_apart(
    agent_client: TestClient, db: Session, make_record, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session, project = _mint_turn_with_project(db, user)
    base = _network_in(db, project, make_record, tmp_path)
    twin = _network_in(db, project, make_record, tmp_path / "twin")

    r = _compare(agent_client, token, [str(base.id), str(twin.id)])

    assert r.status_code == 201, r.text
    assert [n["label"] for n in r.json()["networks"]] == [
        f"raw ({str(base.id)[:8]})",
        f"raw ({str(twin.id)[:8]})",
    ]


def test_agent_network_cost_comparison_names_the_unsolved_member(
    agent_client: TestClient, db: Session, make_record, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session, project = _mint_turn_with_project(db, user)
    base = _network_in(db, project, make_record, tmp_path)
    other = _network_in(db, project, make_record, tmp_path, name="other")

    r = _compare(
        agent_client, token, [str(base.id), str(other.id)], kind="cost_compare"
    )

    assert r.status_code == 422
    assert "raw, other not solved" in r.json()["detail"]


def test_agent_network_comparison_of_a_foreign_network_is_404(
    agent_client: TestClient, db: Session, make_record, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session, project = _mint_turn_with_project(db, user)
    _other_token, _other_session, other_project = _mint_turn_with_project(db, user)
    mine = _network_in(db, project, make_record, tmp_path)
    theirs = _network_in(db, other_project, make_record, tmp_path, name="theirs")

    r = _compare(agent_client, token, [str(mine.id), str(theirs.id)])

    assert r.status_code == 404


def test_agent_network_comparison_needs_two_to_eight_distinct_networks(
    agent_client: TestClient, db: Session, make_record, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session, project = _mint_turn_with_project(db, user)
    mine = _network_in(db, project, make_record, tmp_path)

    assert _compare(agent_client, token, [str(mine.id)]).status_code == 422
    assert (
        _compare(agent_client, token, [str(mine.id), str(mine.id)]).status_code == 422
    )
    nine = [str(uuid.uuid4()) for _ in range(9)]
    assert _compare(agent_client, token, nine).status_code == 422


# --- POST /agent/monitors --------------------------------------------------


def test_post_monitor_arms_a_project_run_the_session_did_not_start(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    backend = _add_backend(agent_client.app, db)
    run = Run(
        id=uuid.uuid4(),
        backend_id=backend.id,
        project_id=project.id,
        workflow="x",
        configfile="ui.yaml",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()

    r = agent_client.post(
        f"{AGENT_PREFIX}/monitors",
        json={"subject_id": str(run.id)},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "run"
    assert body["subject_id"] == str(run.id)
    assert body["state"] == "armed"
    assert body["run_status"] == "RUNNING"
    with new_session() as fresh:
        monitor = fresh.get(AgentMonitor, uuid.UUID(body["id"]))
        assert monitor is not None
        assert monitor.session_id == session.id
        assert monitor.kind == MonitorKind.RUN
        assert monitor.deadline is None


def test_post_monitor_arms_the_callers_task_with_thirty_minute_deadline(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, _project = _mint_turn_with_project(db, user)
    task_id = uuid.uuid4()
    db.add(TaskOwner(task_id=str(task_id), user_id=user.id, label="a task"))
    db.commit()

    r = agent_client.post(
        f"{AGENT_PREFIX}/monitors",
        json={"subject_id": str(task_id)},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "task"
    assert body["subject_id"] == str(task_id)
    assert body["run_status"] is None
    with new_session() as fresh:
        monitor = fresh.get(AgentMonitor, uuid.UUID(body["id"]))
        assert monitor is not None
        assert monitor.session_id == session.id
        assert monitor.kind == MonitorKind.TASK
        assert monitor.deadline is not None
        delta = monitor.deadline - monitors_module.utcnow()
        assert delta <= monitors_module.TASK_DEFAULT_TIMEOUT
        assert delta > monitors_module.TASK_DEFAULT_TIMEOUT - timedelta(minutes=1)


def test_post_monitor_unknown_subject_is_404(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session, _project = _mint_turn_with_project(db, user)

    r = agent_client.post(
        f"{AGENT_PREFIX}/monitors",
        json={"subject_id": str(uuid.uuid4())},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 404, r.text


def test_post_monitor_run_in_another_project_is_404(
    agent_client: TestClient, db: Session
) -> None:
    """A run id that exists, but not in the turn's own project, must read as
    unknown rather than leaking another project's run."""
    user = add_user(db, UserRole.ADMIN)
    token, _session, _project = _mint_turn_with_project(db, user)
    _other_token, _other_session, other_project = _mint_turn_with_project(db, user)
    backend = _add_backend(agent_client.app, db)
    run = Run(
        id=uuid.uuid4(),
        backend_id=backend.id,
        project_id=other_project.id,
        workflow="x",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()

    r = agent_client.post(
        f"{AGENT_PREFIX}/monitors",
        json={"subject_id": str(run.id)},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 404, r.text


def test_post_monitor_task_owned_by_another_user_is_404(
    agent_client: TestClient, db: Session
) -> None:
    """A task id that exists, but was queued by someone else, must read as
    unknown rather than letting a caller watch another user's task."""
    user = add_user(db, UserRole.ADMIN)
    token, _session, _project = _mint_turn_with_project(db, user)
    other_user = add_user(db, UserRole.ADMIN)
    task_id = uuid.uuid4()
    db.add(TaskOwner(task_id=str(task_id), user_id=other_user.id, label="a task"))
    db.commit()

    r = agent_client.post(
        f"{AGENT_PREFIX}/monitors",
        json={"subject_id": str(task_id)},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 404, r.text


def test_post_monitor_timeout_above_cap_is_422(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session, _project = _mint_turn_with_project(db, user)

    r = agent_client.post(
        f"{AGENT_PREFIX}/monitors",
        json={"subject_id": str(uuid.uuid4()), "timeout": 7201},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422, r.text


def test_post_monitor_passed_timeout_sets_the_deadline(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session, project = _mint_turn_with_project(db, user)
    backend = _add_backend(agent_client.app, db)
    run = Run(
        id=uuid.uuid4(),
        backend_id=backend.id,
        project_id=project.id,
        workflow="x",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()

    r = agent_client.post(
        f"{AGENT_PREFIX}/monitors",
        json={"subject_id": str(run.id), "timeout": 60},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200, r.text
    with new_session() as fresh:
        monitor = fresh.get(AgentMonitor, uuid.UUID(r.json()["id"]))
        assert monitor is not None
        assert monitor.deadline is not None
        delta = monitor.deadline - monitors_module.utcnow()
        assert delta <= timedelta(seconds=60)
        assert delta > timedelta(seconds=55)


def _cancel(client: TestClient, token: str, run: Run) -> httpx.Response:
    return client.post(
        f"{AGENT_PREFIX}/runs/{run.id}/cancel",
        headers={"Authorization": f"Bearer {token}"},
    )


@pytest.fixture
def stopped_runs(monkeypatch) -> list[tuple[uuid.UUID, bool]]:
    """Record the background job stops instead of reaching a backend."""
    stopped: list[tuple[uuid.UUID, bool]] = []
    monkeypatch.setattr(
        control,
        "stop_cancelled_run",
        lambda run_id, *, prefect_cancel: stopped.append((run_id, prefect_cancel)),
    )
    return stopped


def test_agent_run_cancel_settles_own_queued_run(
    agent_client: TestClient, db: Session, stopped_runs: list[tuple[uuid.UUID, bool]]
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    run = _add_run(db, agent_client.app, project, session.id)
    run.status = RunStatus.QUEUED
    db.commit()

    r = _cancel(agent_client, token, run)

    assert r.status_code == 200
    assert r.json() == {
        "run_id": str(run.id),
        "status": "CANCELLED",
        "cancelled": True,
    }
    db.refresh(run)
    assert run.status is RunStatus.CANCELLED
    assert stopped_runs == [(run.id, True)]


def test_agent_run_cancel_refuses_a_ui_started_run(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user)
    run = _add_run(db, agent_client.app, project, None)

    r = _cancel(agent_client, token, run)

    assert r.status_code == 403
    assert r.json()["detail"] == (
        f"run {run.id} was not started by this session; "
        "the user must cancel it from the run page"
    )
    db.refresh(run)
    assert run.status is RunStatus.RUNNING


def test_agent_run_cancel_refuses_another_sessions_run(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, project = _mint_turn_with_project(db, user)
    other = AgentSession(user_id=user.id, project_id=project.id)
    db.add(other)
    db.commit()
    run = _add_run(db, agent_client.app, project, other.id)

    assert _cancel(agent_client, token, run).status_code == 403
    db.refresh(run)
    assert run.status is RunStatus.RUNNING


def test_agent_run_cancel_of_another_project_is_404(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _, _ = _mint_turn_with_project(db, user)
    _t, other_session, other_project = _mint_turn_with_project(db, user)
    run = _add_run(db, agent_client.app, other_project, other_session.id)

    r = _cancel(agent_client, token, run)

    assert r.status_code == 404
    assert r.json()["detail"] == "Run not found"


def test_agent_run_cancel_viewer_token_is_403(
    agent_client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    _token, session, project = _mint_turn_with_project(db, owner)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    viewer_token = _mint_turn(db, viewer, project)
    run = _add_run(db, agent_client.app, project, session.id)

    assert _cancel(agent_client, viewer_token, run).status_code == 403
    db.refresh(run)
    assert run.status is RunStatus.RUNNING


def test_agent_run_cancel_of_a_terminal_run_is_a_no_op(
    agent_client: TestClient, db: Session, stopped_runs: list[tuple[uuid.UUID, bool]]
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, session, project = _mint_turn_with_project(db, user)
    run = _add_run(db, agent_client.app, project, session.id)
    run.status = RunStatus.COMPLETED
    db.commit()

    r = _cancel(agent_client, token, run)

    assert r.status_code == 200
    assert r.json() == {
        "run_id": str(run.id),
        "status": "COMPLETED",
        "cancelled": False,
    }
    assert stopped_runs == []


def test_agent_network_statistics_carry_a_profile_and_sum_groups(
    agent_client: TestClient, db: Session, make_record, tmp_path: Path
) -> None:
    user = add_user(db, UserRole.ADMIN)
    token, _session, project = _mint_turn_with_project(db, user)
    network = _network_in(db, project, make_record, tmp_path)

    r = agent_client.post(
        f"{AGENT_PREFIX}/networks/statistics",
        json={
            "network_ids": [str(network.id)],
            "specs": [
                {
                    "key": "cap",
                    "statistic": "installed_capacity",
                    "parameters": {"groupby": "carrier"},
                },
                {
                    "key": "grouped",
                    "statistic": "installed_capacity",
                    "parameters": {"groupby": "carrier"},
                    "groups": {"Renewables": ["wind"]},
                },
                {
                    "key": "needs_bus",
                    "statistic": "installed_capacity",
                    "parameters": {"groupby": "carrier"},
                    "groups": "use_sector",
                },
            ],
        },
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200, r.text
    results = r.json()["results"]
    cap = results["cap"]
    assert cap["ok"]["carriers"] == ["wind"]
    assert cap["profile"]["rows"] == 1
    assert cap["profile"]["top_rows"][0]["share_pct"] == 100.0
    assert cap["notes"] == []
    grouped = results["grouped"]
    assert [row[-1] for row in grouped["ok"]["index"]] == ["Renewables"]
    assert grouped["ok"]["data"] == cap["ok"]["data"]
    assert "needs parameters.bus_carrier" in results["needs_bus"]["error"]


# --- the playground tile ---------------------------------


def test_a_session_from_the_playground_tile_is_bobs_with_the_tile(
    agent_client, db: Session
) -> None:
    """The tile is context, and the session is created with the playground
    skill recorded, in effect from the first turn."""
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "project_id": _new_project_id(db),
            "name": "chat",
            "study_type": "playground",
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["study_type"] == "playground"
    session = db.get(AgentSession, uuid.UUID(r.json()["id"]))
    assert session.skills == ["playground"]


def test_session_title_source_follows_how_the_name_was_set(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    pid = str(project.id)

    r = agent_client.post(f"{AGENT_PREFIX}/sessions/", json={"project_id": pid})
    default_id = uuid.UUID(r.json()["id"])
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "chat", "project_id": pid}
    )
    named_id = uuid.UUID(r.json()["id"])

    db.expire_all()
    assert db.get(AgentSession, default_id).title_source == TitleSource.DERIVED
    assert db.get(AgentSession, named_id).title_source == TitleSource.USER

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{default_id}", json={"instructions": "x"}
    )
    db.expire_all()
    assert db.get(AgentSession, default_id).title_source == TitleSource.DERIVED

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{default_id}", json={"name": "Renamed"}
    )
    assert r.status_code == 200
    db.expire_all()
    assert db.get(AgentSession, default_id).title_source == TitleSource.USER
