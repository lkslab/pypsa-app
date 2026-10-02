"""Artifact back-channel: report.md, specs.yaml, bundle.yaml over turn tokens."""

import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
    Report,
    Run,
    RunStatus,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.referee.report import report_scaffold
from pypsa_app.backend.services.agent.artifacts import write_artifact
from pypsa_app.backend.services.projects.workdir import (
    project_dir,
    read_report_file,
    session_dir,
)
from pypsa_app.backend.services.report import create_report
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.utils.agent_token import mint_turn_token
from tests.helpers.agent import mint_turn
from tests.helpers.git import mark_checkout
from tests.helpers.report import fill_todo as _fill_todo
from tests.helpers.report import plot_directive as _plot_directive


def _report_text(db: Session, project: Project, session: AgentSession) -> str:
    """The session's report row's current markdown, refreshed from the db."""
    db.refresh(session)
    assert session.report_id is not None
    return read_report_file(project, session.report_id)


AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"

_BUNDLE_TEXT = """\
schema_version: "1"
problem: "test problem"
model: pypsa-eur
version_anchor:
  ref: abc123
  date: "2024-01-01"
iterations:
  - id: 1
    trigger:
      kind: initial
    changes:
      - kind: config
        payload:
          key: some.config.key
          value: 5
        justified_by:
          book: generation_conversion
          card: some-card
          rung: L2
"""


def materialize(project: Project) -> None:
    """What a clone leaves behind, as far as the store cares, a .git marker."""
    mark_checkout(project_dir(project))


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        knowledge_root=FIXTURE_ROOT,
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


def _add_project(db: Session, owner: User) -> Project:
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    return project


def _get(agent_client: TestClient, token: str, name: str):
    return agent_client.get(
        f"{AGENT_PREFIX}/artifacts/{name}",
        headers={"Authorization": f"Bearer {token}"},
    )


def _put(agent_client: TestClient, token: str, name: str, content: str):
    return agent_client.put(
        f"{AGENT_PREFIX}/artifacts/{name}",
        json={"content": content},
        headers={"Authorization": f"Bearer {token}"},
    )


def _edit(
    agent_client: TestClient, token: str, name: str, old_string: str, new_string: str
):
    return agent_client.post(
        f"{AGENT_PREFIX}/artifacts/{name}/edit",
        json={"old_string": old_string, "new_string": new_string},
        headers={"Authorization": f"Bearer {token}"},
    )


def test_get_report_returns_scaffold_and_creates_no_report_row(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)

    r = _get(agent_client, token, "report.md")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "report.md"
    assert body["content"] == report_scaffold()
    db.refresh(session)
    assert session.report_id is None


def test_get_specs_scaffolds_and_creates_session_dir(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)

    r = _get(agent_client, token, "specs.yaml")

    assert r.status_code == 200, r.text
    assert 'schema_version: "1"' in r.json()["content"]
    assert (session_dir(project, session.id) / "specs.yaml").is_file()


def test_get_missing_bundle_is_422(agent_client: TestClient, db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    r = _get(agent_client, token, "bundle.yaml")

    assert r.status_code == 422
    assert "bundle.yaml" in r.json()["detail"]


def test_get_unknown_artifact_name_is_422(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    r = _get(agent_client, token, "not-an-artifact.txt")

    assert r.status_code == 422


def test_put_corrupted_report_returns_failing_verdict_but_persists(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)

    r = _put(agent_client, token, "report.md", "not a valid report at all")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "report.md"
    findings = body["verdict"]["findings"]
    assert any(f["level"] == "fail" for f in findings)
    assert _report_text(db, project, session) == "not a valid report at all"


def test_put_valid_specs_returns_zero_fails(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    r = _put(agent_client, token, "specs.yaml", 'schema_version: "1"\nkeys: {}\n')

    assert r.status_code == 200, r.text
    findings = r.json()["verdict"]["findings"]
    assert not any(f["level"] == "fail" for f in findings)


def test_put_specs_returns_a_specs_verdict(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    r = _put(agent_client, token, "specs.yaml", 'schema_version: "1"\nkeys: {}\n')

    assert r.json()["verdict"]["checker"] == "specs"


def test_the_retired_tracker_artifact_name_is_unknown(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    # The retired name is kept on purpose: it must stay refused.
    retired = "tracker.yaml"
    assert _get(agent_client, token, retired).status_code == 422
    assert _put(agent_client, token, retired, "x: 1\n").status_code == 422


_RUNS_ENTRY = "  runs:\n    value: {value}\n    why: bundle runs\n"


def test_put_specs_rewriting_runs_is_refused_and_leaves_the_file(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)
    head = 'schema_version: "1"\nkeys:\n'
    first = head + _RUNS_ENTRY.format(value="[run-a]")
    assert _put(agent_client, token, "specs.yaml", first).status_code == 200

    appended = head + _RUNS_ENTRY.format(value="[run-a, run-b]")
    assert _put(agent_client, token, "specs.yaml", appended).status_code == 200

    rewritten = head + _RUNS_ENTRY.format(value="[run-b]")
    r = _put(agent_client, token, "specs.yaml", rewritten)

    assert r.status_code == 422
    assert "runs" in r.json()["detail"]
    assert (session_dir(project, session.id) / "specs.yaml").read_text() == appended


def test_put_bundle_runs_bundle_and_config_static_checks(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    r = _put(agent_client, token, "bundle.yaml", _BUNDLE_TEXT)

    assert r.status_code == 200, r.text
    codes = {f["code"] for f in r.json()["verdict"]["findings"]}
    # bundle.py: an L2 rung is not allowed for a 'config' change.
    assert "kind-rung-mismatch" in codes
    # config_static.py: the model checkout has no script/rule reading this key.
    assert "dead-key" in codes


def test_edit_ambiguous_old_string_is_422(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)
    content = "line one\nline one\n"
    _put(agent_client, token, "report.md", content)

    r = _edit(agent_client, token, "report.md", "line one", "line two")

    assert r.status_code == 422
    assert "not unique" in r.json()["detail"]


def test_edit_not_found_old_string_is_422(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)
    _put(agent_client, token, "report.md", "hello\n")

    r = _edit(agent_client, token, "report.md", "does-not-exist", "x")

    assert r.status_code == 422
    assert "not found" in r.json()["detail"]


def test_edit_unique_old_string_persists_and_returns_verdict(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)
    _put(agent_client, token, "report.md", "hello world\n")

    r = _edit(agent_client, token, "report.md", "hello", "goodbye")

    assert r.status_code == 200, r.text
    assert _report_text(db, project, session) == "goodbye world\n"


def test_report_is_readable_and_writable_on_an_unmaterialized_provisioned_project(
    agent_client: TestClient, db: Session
) -> None:
    """No clone has ever been materialized, but the session (created at
    session-create) is all report.md/specs.yaml need. Reading report.md
    creates no report row, writing it does."""
    user = add_user(db)
    project = _add_project(db, user)
    token, session = mint_turn(db, user, project)

    r = _get(agent_client, token, "report.md")

    assert r.status_code == 200, r.text
    db.refresh(session)
    assert session.report_id is None

    r = _put(agent_client, token, "report.md", "hello\n")

    assert r.status_code == 200, r.text
    assert _report_text(db, project, session) == "hello\n"


def test_write_artifact_on_a_bound_session_writes_the_bound_report(
    db: Session,
) -> None:
    """report.md on a session bound to an existing report (Task 1) writes
    that report in place instead of creating a second one."""
    user = add_user(db)
    project = _add_project(db, user)
    report = create_report(db, project, "Overview", "## Original\n")
    session = AgentSession(user_id=user.id, project_id=project.id, report_id=report.id)
    db.add(session)
    db.commit()
    before = len(db.scalars(select(Report)).all())

    write_artifact(db, session, "report.md", "## A\nbody")

    assert read_report_file(project, report.id) == "## A\nbody"
    assert len(db.scalars(select(Report)).all()) == before
    db.refresh(session)
    assert session.report_id == report.id


def test_put_report_with_bad_ref_carries_refs_unresolvable(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)
    content = "<!-- refs: regulation.csv DE-does-not-exist -->\n"

    r = _put(agent_client, token, "report.md", content)

    assert r.status_code == 200, r.text
    codes = {f["code"] for f in r.json()["verdict"]["findings"]}
    assert "refs-unresolvable" in codes


def test_put_report_naming_a_run_in_this_project_has_no_entity_ref_fail(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="x",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()
    content = f':run{{id="{run.id}"}}\n'

    r = _put(agent_client, token, "report.md", content)

    assert r.status_code == 200, r.text
    codes = {f["code"] for f in r.json()["verdict"]["findings"]}
    assert "entity-ref-unresolvable" not in codes


def test_put_report_naming_a_run_in_another_project_fails_entity_ref_unresolvable(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    other_project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)
    foreign_run = Run(
        id=uuid.uuid4(),
        project_id=other_project.id,
        workflow="x",
        status=RunStatus.COMPLETED,
    )
    db.add(foreign_run)
    db.commit()
    content = f':run{{id="{foreign_run.id}"}}\n'

    r = _put(agent_client, token, "report.md", content)

    assert r.status_code == 200, r.text
    codes = {f["code"] for f in r.json()["verdict"]["findings"]}
    assert "entity-ref-unresolvable" in codes


def test_put_report_naming_a_random_uuid_fails_entity_ref_unresolvable(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)
    content = f':run{{id="{uuid.uuid4()}"}}\n'

    r = _put(agent_client, token, "report.md", content)

    assert r.status_code == 200, r.text
    codes = {f["code"] for f in r.json()["verdict"]["findings"]}
    assert "entity-ref-unresolvable" in codes


def _check(agent_client: TestClient, token: str, stage: str | None = None):
    params = {"stage": stage} if stage is not None else {}
    return agent_client.get(
        f"{AGENT_PREFIX}/artifacts/check",
        params=params,
        headers={"Authorization": f"Bearer {token}"},
    )


def test_check_at_scoping_scaffolds_specs_and_passes_without_a_report_row(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)

    r = _check(agent_client, token, "scoping")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stage"] == "scoping"
    assert body["run_prefix"] is None
    assert body["passed"] is True
    assert not any(f["level"] == "fail" for f in body["report"]["findings"])
    assert not any(f["level"] == "fail" for f in body["specs"]["findings"])
    db.refresh(session)
    assert session.report_id is None
    assert (session_dir(project, session.id) / "specs.yaml").is_file()


def test_check_at_pre_bundle_on_scaffold_fails_missing_slots(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    r = _check(agent_client, token, "pre-bundle")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["passed"] is False
    report_fail_codes = {
        f["code"] for f in body["report"]["findings"] if f["level"] == "fail"
    }
    specs_fail_codes = {
        f["code"] for f in body["specs"]["findings"] if f["level"] == "fail"
    }
    assert report_fail_codes
    assert "key-missing" in specs_fail_codes


def test_check_post_oracle_populates_run_prefix_when_a_bundle_run_completed(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        agent_session_id=session.id,
        workflow="https://example.invalid/wf",
        configfile="config.yaml",
        kind="bundle",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()

    # Only "result" (satisfied below) is satisfied. The other three required
    # Results figures stay as unfilled TODO lines and fail the section.
    report_text = _fill_todo(
        report_scaffold(),
        "result",
        _plot_directive("result"),
    )
    _put(agent_client, token, "report.md", report_text)

    r = _check(agent_client, token, "post-oracle")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["run_prefix"] == str(run.id)
    report_fail_codes = {
        f["code"] for f in body["report"]["findings"] if f["level"] == "fail"
    }
    # Results carries only one satisfied figure out of its four due, so the
    # section-level figure check still fails.
    assert "figures-results" in report_fail_codes
    assert body["passed"] is False


def test_check_post_oracle_without_bundle_run_has_null_run_prefix(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    r = _check(agent_client, token, "post-oracle")

    assert r.status_code == 200, r.text
    assert r.json()["run_prefix"] is None


def test_check_invalid_stage_is_422(agent_client: TestClient, db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    r = _check(agent_client, token, "not-a-stage")

    assert r.status_code == 422


def test_foreign_turn_token_is_rejected(agent_client: TestClient, db: Session) -> None:
    """A token minted for a turn that belongs to a different user is invalid."""
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    _real_token, session = mint_turn(db, user, project)
    turn = session.messages[0]

    stranger = add_user(db)
    forged_token = mint_turn_token(stranger.id, turn.id)

    r = _get(agent_client, forged_token, "report.md")

    assert r.status_code == 401
