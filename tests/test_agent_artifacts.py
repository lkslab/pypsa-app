"""Artifact back-channel: specs.yaml and bundle.yaml over turn tokens."""

import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.auth.credentials import mint_scoped_credential
from pypsa_app.backend.kernel.workdir import (
    project_dir,
    session_dir,
    submission_file_relpath,
)
from pypsa_app.backend.models import (
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    RunStatus,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent import mint_turn
from tests.helpers.git import mark_checkout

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
          card: some-carrier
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
    project = Project(name="p", workflow_url="https://github.com/lkslab/pypsa-eur")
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


def test_specs_scaffold_differs_between_profiled_and_unprofiled_projects(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    profiled = _add_project(db, user)
    unprofiled = _add_project(db, user)
    unprofiled.workflow_url = "http://gitserver/workflow.git"
    db.commit()
    scaffolds = []
    for project in (profiled, unprofiled):
        materialize(project)
        token, _session = mint_turn(db, user, project)
        scaffolds.append(_get(agent_client, token, "specs.yaml").json()["content"])

    assert scaffolds[0] != scaffolds[1]
    assert "countries" in scaffolds[1]
    assert "countries" in scaffolds[0]
    flag = "REQUIRED before BUNDLE READY"
    assert flag in scaffolds[0].split("countries", 1)[1].splitlines()[0]
    assert flag not in scaffolds[1].split("countries", 1)[1].splitlines()[0]


def test_specs_scaffold_before_the_clone_takes_the_default_profile(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    project.workflow_url = None
    db.commit()
    materialize(project)
    token, _session = mint_turn(db, user, project)

    content = _get(agent_client, token, "specs.yaml").json()["content"]

    flag = "REQUIRED before BUNDLE READY"
    assert flag in content.split("countries", 1)[1].splitlines()[0]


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


def test_put_bundle_surfaces_staging_findings_at_write_time(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)
    staged = (
        _BUNDLE_TEXT
        + """\
      - kind: code
        payload:
          file: scripts/x.py
          content: "--- a/x\\n+++ b/x\\n"
        justified_by:
          book: generation_conversion
          card: some-carrier
          rung: L2
"""
    )
    staged = staged.replace("problem:", "methods: [patched]\nproblem:", 1)

    r = _put(agent_client, token, "bundle.yaml", staged)

    assert r.status_code == 200, r.text
    codes = {f["code"] for f in r.json()["verdict"]["findings"]}
    # staging.py: a diff where a whole file belongs, the payload staged, and
    # no checkout to compare new paths against.
    assert {"diff-payload", "submission-staged", "no-model-checkout"} <= codes


def test_edit_ambiguous_old_string_is_422(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)
    content = "line one\nline one\n"
    _put(agent_client, token, "specs.yaml", content)

    r = _edit(agent_client, token, "specs.yaml", "line one", "line two")

    assert r.status_code == 422
    assert "not unique" in r.json()["detail"]


def test_edit_not_found_old_string_is_422(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)
    _put(agent_client, token, "specs.yaml", "hello\n")

    r = _edit(agent_client, token, "specs.yaml", "does-not-exist", "x")

    assert r.status_code == 422
    assert "not found" in r.json()["detail"]


def test_edit_unique_old_string_persists_and_returns_verdict(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)
    _put(agent_client, token, "specs.yaml", "hello world\n")

    r = _edit(agent_client, token, "specs.yaml", "hello", "goodbye")

    assert r.status_code == 200, r.text
    assert (
        session_dir(project, session.id) / "specs.yaml"
    ).read_text() == "goodbye world\n"


def test_specs_is_readable_and_writable_on_an_unmaterialized_provisioned_project(
    agent_client: TestClient, db: Session
) -> None:
    """No clone has ever been materialized, but the session dir (created at
    session-create) is all specs.yaml needs."""
    user = add_user(db)
    project = _add_project(db, user)
    token, session = mint_turn(db, user, project)

    r = _get(agent_client, token, "specs.yaml")

    assert r.status_code == 200, r.text

    r = _put(agent_client, token, "specs.yaml", "hello\n")

    assert r.status_code == 200, r.text
    assert (session_dir(project, session.id) / "specs.yaml").read_text() == "hello\n"


def _check(agent_client: TestClient, token: str, stage: str | None = None):
    params = {"stage": stage} if stage is not None else {}
    return agent_client.get(
        f"{AGENT_PREFIX}/artifacts/check",
        params=params,
        headers={"Authorization": f"Bearer {token}"},
    )


def test_check_at_scoping_scaffolds_specs_and_passes(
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
    assert body["run_prefixes"] == []
    assert body["passed"] is True
    assert "report" not in body
    assert not any(f["level"] == "fail" for f in body["specs"]["findings"])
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
    specs_fail_codes = {
        f["code"] for f in body["specs"]["findings"] if f["level"] == "fail"
    }
    assert "key-missing" in specs_fail_codes


def test_check_post_oracle_lists_the_settled_runs(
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
        configfile=submission_file_relpath(session.id, 1, "config.yaml"),
        kind="bundle",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()

    r = _check(agent_client, token, "post-oracle")

    assert r.status_code == 200, r.text
    assert r.json()["run_prefixes"] == [str(run.id)]


def test_check_post_oracle_without_bundle_run_has_no_run_prefixes(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    r = _check(agent_client, token, "post-oracle")

    assert r.status_code == 200, r.text
    assert r.json()["run_prefixes"] == []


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
    forged_token = mint_scoped_credential(stranger.id, project.id, turn.id, kind="turn")

    r = _get(agent_client, forged_token, "specs.yaml")

    assert r.status_code == 401
