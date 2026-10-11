"""Artifact back-channel: specs.yaml, bundle.yaml over turn tokens."""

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
from tests.test_referee_specs import GOOD_SPECS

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


_EMISSIONS_KEY = (
    '  emissions_target:\n    value: null\n    why: "the user wants an uncapped run"\n'
)
_SPECS_WITHOUT_EMISSIONS = GOOD_SPECS.replace(_EMISSIONS_KEY, "")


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
    _put(agent_client, token, "bundle.yaml", _BUNDLE_TEXT)

    r = _edit(agent_client, token, "bundle.yaml", "\n", " ")

    assert r.status_code == 422
    assert "not unique" in r.json()["detail"]


def test_edit_not_found_old_string_is_422(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)
    _put(agent_client, token, "bundle.yaml", _BUNDLE_TEXT)

    r = _edit(agent_client, token, "bundle.yaml", "does-not-exist", "x")

    assert r.status_code == 422
    assert "not found" in r.json()["detail"]


def test_edit_unique_old_string_persists_and_returns_verdict(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)
    _put(agent_client, token, "bundle.yaml", _BUNDLE_TEXT)

    r = _edit(agent_client, token, "bundle.yaml", "test problem", "other problem")

    assert r.status_code == 200, r.text
    on_disk = (session_dir(project, session.id) / "bundle.yaml").read_text()
    assert on_disk == _BUNDLE_TEXT.replace("test problem", "other problem")


def _check(agent_client: TestClient, token: str, stage: str | None = None):
    params = {"stage": stage} if stage is not None else {}
    return agent_client.get(
        f"{AGENT_PREFIX}/artifacts/check",
        params=params,
        headers={"Authorization": f"Bearer {token}"},
    )


def _bundle_run(db: Session, project: Project, session, status: RunStatus) -> Run:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        agent_session_id=session.id,
        workflow="https://example.invalid/wf",
        configfile="config.yaml",
        kind="bundle",
        status=status,
    )
    db.add(run)
    db.commit()
    return run


def test_check_in_a_fresh_session_is_scoping_and_scaffolds_specs(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)

    r = _check(agent_client, token)

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stage"] == "scoping"
    assert body["run_prefix"] is None
    assert body["passed"] is True
    assert "report" not in body
    assert not any(f["level"] == "fail" for f in body["specs"]["findings"])
    db.refresh(session)
    assert session.report_id is None
    assert (session_dir(project, session.id) / "specs.yaml").is_file()


def test_check_with_passing_specs_is_pre_bundle(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)
    assert _put(agent_client, token, "specs.yaml", GOOD_SPECS).status_code == 200

    body = _check(agent_client, token).json()

    assert body["stage"] == "pre-bundle"
    assert body["run_prefix"] is None
    assert body["passed"] is True


def test_check_with_a_completed_bundle_run_is_post_oracle_with_its_run_prefix(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)
    run = _bundle_run(db, project, session, RunStatus.COMPLETED)

    body = _check(agent_client, token).json()

    assert body["stage"] == "post-oracle"
    assert body["run_prefix"] == str(run.id)


def test_check_with_a_failed_bundle_run_is_post_oracle_without_run_prefix(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)
    _bundle_run(db, project, session, RunStatus.FAILED)

    body = _check(agent_client, token).json()

    assert body["stage"] == "post-oracle"
    assert body["run_prefix"] is None


def test_a_stale_stage_query_param_is_ignored(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    r = _check(agent_client, token, "post-oracle")

    assert r.status_code == 200, r.text
    assert r.json()["stage"] == "scoping"


def test_a_specs_write_dropping_a_pre_bundle_key_fails_in_a_pre_bundle_session(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)
    _put(agent_client, token, "specs.yaml", GOOD_SPECS)
    assert _SPECS_WITHOUT_EMISSIONS != GOOD_SPECS

    r = _put(agent_client, token, "specs.yaml", _SPECS_WITHOUT_EMISSIONS)

    assert r.status_code == 200, r.text
    fails = [f for f in r.json()["verdict"]["findings"] if f["level"] == "fail"]
    assert any("emissions_target" in str(f) for f in fails)


def test_the_same_specs_write_in_a_scoping_session_does_not_fail(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)
    r = _put(agent_client, token, "specs.yaml", _SPECS_WITHOUT_EMISSIONS)

    assert r.status_code == 200, r.text
    assert not any(f["level"] == "fail" for f in r.json()["verdict"]["findings"])


def test_report_md_is_an_unknown_artifact_name(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)

    assert _get(agent_client, token, "report.md").status_code == 422
    assert _put(agent_client, token, "report.md", "x\n").status_code == 422
    assert _edit(agent_client, token, "report.md", "a", "b").status_code == 422
    db.refresh(session)
    assert session.report_id is None


def test_check_returns_only_the_specs_verdict(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    r = _check(agent_client, token)

    assert r.status_code == 200, r.text
    body = r.json()
    assert "report" not in body
    assert body["specs"]["checker"] == "specs"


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
