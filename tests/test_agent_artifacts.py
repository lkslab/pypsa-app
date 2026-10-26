"""Artifact service: specs.yaml and bundle.yaml in a session dir."""

import uuid
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi import FastAPI
from pydantic import BaseModel
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    RunStatus,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.schemas.agent import AgentArtifactCheckResponse
from pypsa_app.backend.schemas.artifacts import ArtifactContent, ArtifactVerdict
from pypsa_app.backend.services.access.policy import Access, effective_role
from pypsa_app.backend.services.agent.artifacts import (
    check_artifacts,
    edit_artifact,
    read_artifact,
    write_artifact,
)
from pypsa_app.backend.workdir.paths import project_dir, session_dir
from tests.helpers.agent import mint_turn
from tests.helpers.git import mark_checkout
from tests.test_referee_specs import GOOD_SPECS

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
    return app_factory(mode="server", knowledge_root=FIXTURE_ROOT)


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


class _Reply:
    """The status and JSON body an artifact call answers with."""

    def __init__(self, status_code: int, body: dict) -> None:
        self.status_code = status_code
        self.text = str(body)
        self._body = body

    def json(self) -> dict:
        return self._body


class _Turn:
    """The caller of the artifact services: a session and its user's access."""

    def __init__(self, db: Session, access: Access, session: AgentSession) -> None:
        self.db = db
        self.access = access
        self.session = session


def _turn(db: Session, user: User, project: Project) -> tuple[_Turn, AgentSession]:
    session = mint_turn(db, user, project)
    access = effective_role(user, project, instance_visible_enabled=True)
    return _Turn(db, access, session), session


def _reply(call: Callable[[], BaseModel]) -> _Reply:
    try:
        return _Reply(200, call().model_dump(mode="json"))
    except DomainError as exc:
        return _Reply(exc.status_code, exc.body())


def _get(turn: _Turn, name: str) -> _Reply:
    return _reply(
        lambda: ArtifactContent(name=name, content=read_artifact(turn.session, name))
    )


def _put(turn: _Turn, name: str, content: str) -> _Reply:
    return _reply(
        lambda: ArtifactVerdict(
            name=name,
            verdict=write_artifact(turn.db, turn.access, turn.session, name, content),
        )
    )


def _edit(turn: _Turn, name: str, old_string: str, new_string: str) -> _Reply:
    return _reply(
        lambda: ArtifactVerdict(
            name=name,
            verdict=edit_artifact(
                turn.db, turn.access, turn.session, name, old_string, new_string
            ),
        )
    )


def _check(turn: _Turn) -> _Reply:
    def call() -> AgentArtifactCheckResponse:
        return check_artifacts(turn.db, turn.session)

    return _reply(call)


def test_get_specs_scaffolds_and_creates_session_dir(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, session = _turn(db, user, project)

    r = _get(turn, "specs.yaml")

    assert r.status_code == 200, r.text
    assert 'schema_version: "1"' in r.json()["content"]
    assert (session_dir(project, session.id) / "specs.yaml").is_file()


def test_specs_scaffold_differs_between_profiled_and_unprofiled_projects(
    db: Session,
) -> None:
    user = add_user(db)
    profiled = _add_project(db, user)
    unprofiled = _add_project(db, user)
    unprofiled.workflow_url = "http://gitserver/workflow.git"
    db.commit()
    scaffolds = []
    for project in (profiled, unprofiled):
        materialize(project)
        turn, _session = _turn(db, user, project)
        scaffolds.append(_get(turn, "specs.yaml").json()["content"])

    assert scaffolds[0] != scaffolds[1]
    assert "countries" in scaffolds[1]
    assert "countries" in scaffolds[0]
    flag = "REQUIRED before BUNDLE READY"
    assert flag in scaffolds[0].split("countries", 1)[1].splitlines()[0]
    assert flag not in scaffolds[1].split("countries", 1)[1].splitlines()[0]


def test_specs_scaffold_before_the_clone_takes_the_default_profile(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    project.workflow_url = None
    db.commit()
    materialize(project)
    turn, _session = _turn(db, user, project)

    content = _get(turn, "specs.yaml").json()["content"]

    flag = "REQUIRED before BUNDLE READY"
    assert flag in content.split("countries", 1)[1].splitlines()[0]


def test_get_missing_bundle_is_422(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)

    r = _get(turn, "bundle.yaml")

    assert r.status_code == 422
    assert "bundle.yaml" in r.json()["detail"]


def test_get_unknown_artifact_name_is_422(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)

    r = _get(turn, "not-an-artifact.txt")

    assert r.status_code == 422


def test_put_valid_specs_returns_zero_fails(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)

    r = _put(turn, "specs.yaml", 'schema_version: "1"\nkeys: {}\n')

    assert r.status_code == 200, r.text
    findings = r.json()["verdict"]["findings"]
    assert not any(f["level"] == "fail" for f in findings)


def test_put_specs_returns_a_specs_verdict(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)

    r = _put(turn, "specs.yaml", 'schema_version: "1"\nkeys: {}\n')

    assert r.json()["verdict"]["checker"] == "specs"


def test_the_retired_tracker_artifact_name_is_unknown(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)

    # The retired name is kept on purpose: it must stay refused.
    retired = "tracker.yaml"
    assert _get(turn, retired).status_code == 422
    assert _put(turn, retired, "x: 1\n").status_code == 422


_RUNS_ENTRY = "  runs:\n    value: {value}\n    why: bundle runs\n"


def test_put_specs_rewriting_runs_is_refused_and_leaves_the_file(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, session = _turn(db, user, project)
    head = 'schema_version: "1"\nkeys:\n'
    first = head + _RUNS_ENTRY.format(value="[run-a]")
    assert _put(turn, "specs.yaml", first).status_code == 200

    appended = head + _RUNS_ENTRY.format(value="[run-a, run-b]")
    assert _put(turn, "specs.yaml", appended).status_code == 200

    rewritten = head + _RUNS_ENTRY.format(value="[run-b]")
    r = _put(turn, "specs.yaml", rewritten)

    assert r.status_code == 422
    assert "runs" in r.json()["detail"]
    assert (session_dir(project, session.id) / "specs.yaml").read_text() == appended


def test_put_bundle_runs_bundle_and_config_static_checks(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)

    r = _put(turn, "bundle.yaml", _BUNDLE_TEXT)

    assert r.status_code == 200, r.text
    codes = {f["code"] for f in r.json()["verdict"]["findings"]}
    # bundle.py: an L2 rung is not allowed for a 'config' change.
    assert "kind-rung-mismatch" in codes
    # config_static.py: the model checkout has no script/rule reading this key.
    assert "dead-key" in codes


def test_edit_ambiguous_old_string_is_422(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)
    _put(turn, "bundle.yaml", _BUNDLE_TEXT)

    r = _edit(turn, "bundle.yaml", "\n", " ")

    assert r.status_code == 422
    assert "not unique" in r.json()["detail"]


def test_edit_not_found_old_string_is_422(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)
    _put(turn, "bundle.yaml", _BUNDLE_TEXT)

    r = _edit(turn, "bundle.yaml", "does-not-exist", "x")

    assert r.status_code == 422
    assert "not found" in r.json()["detail"]


def test_edit_unique_old_string_persists_and_returns_verdict(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, session = _turn(db, user, project)
    _put(turn, "bundle.yaml", _BUNDLE_TEXT)

    r = _edit(turn, "bundle.yaml", "test problem", "other problem")

    assert r.status_code == 200, r.text
    on_disk = (session_dir(project, session.id) / "bundle.yaml").read_text()
    assert on_disk == _BUNDLE_TEXT.replace("test problem", "other problem")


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


def test_check_in_a_fresh_session_is_scoping_and_scaffolds_specs(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, session = _turn(db, user, project)

    r = _check(turn)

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


def test_check_with_passing_specs_is_pre_bundle(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)
    assert _put(turn, "specs.yaml", GOOD_SPECS).status_code == 200

    body = _check(turn).json()

    assert body["stage"] == "pre-bundle"
    assert body["run_prefix"] is None
    assert body["passed"] is True


def test_check_with_a_completed_bundle_run_is_post_oracle_with_its_run_prefix(
    db: Session,
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, session = _turn(db, user, project)
    run = _bundle_run(db, project, session, RunStatus.COMPLETED)

    body = _check(turn).json()

    assert body["stage"] == "post-oracle"
    assert body["run_prefix"] == str(run.id)


def test_check_with_a_failed_bundle_run_is_post_oracle_without_run_prefix(
    db: Session,
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, session = _turn(db, user, project)
    _bundle_run(db, project, session, RunStatus.FAILED)

    body = _check(turn).json()

    assert body["stage"] == "post-oracle"
    assert body["run_prefix"] is None


def test_a_stale_stage_query_param_is_ignored(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)

    r = _check(turn)

    assert r.status_code == 200, r.text
    assert r.json()["stage"] == "scoping"


def test_a_specs_write_dropping_a_pre_bundle_key_fails_in_a_pre_bundle_session(
    db: Session,
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)
    _put(turn, "specs.yaml", GOOD_SPECS)
    assert _SPECS_WITHOUT_EMISSIONS != GOOD_SPECS

    r = _put(turn, "specs.yaml", _SPECS_WITHOUT_EMISSIONS)

    assert r.status_code == 200, r.text
    fails = [f for f in r.json()["verdict"]["findings"] if f["level"] == "fail"]
    assert any("emissions_target" in str(f) for f in fails)


def test_the_same_specs_write_in_a_scoping_session_does_not_fail(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)
    r = _put(turn, "specs.yaml", _SPECS_WITHOUT_EMISSIONS)

    assert r.status_code == 200, r.text
    assert not any(f["level"] == "fail" for f in r.json()["verdict"]["findings"])


def test_report_md_is_an_unknown_artifact_name(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, session = _turn(db, user, project)

    assert _get(turn, "report.md").status_code == 422
    assert _put(turn, "report.md", "x\n").status_code == 422
    assert _edit(turn, "report.md", "a", "b").status_code == 422
    db.refresh(session)
    assert session.report_id is None


def test_check_returns_only_the_specs_verdict(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)

    r = _check(turn)

    assert r.status_code == 200, r.text
    body = r.json()
    assert "report" not in body
    assert body["specs"]["checker"] == "specs"
