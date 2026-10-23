"""Artifact service: specs.yaml and bundle.yaml in a session dir."""

import uuid
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi import FastAPI
from pydantic import BaseModel
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import (
    project_dir,
    session_dir,
    submission_file_relpath,
)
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
from pypsa_app.backend.policy import Access, effective_role
from pypsa_app.backend.referee.verdict import Stage
from pypsa_app.backend.schemas.agent import AgentArtifactCheckResponse
from pypsa_app.backend.schemas.artifacts import ArtifactContent, ArtifactVerdict
from pypsa_app.backend.services.agent.artifacts import (
    edit_artifact,
    read_artifact,
    write_artifact,
)
from pypsa_app.backend.services.agent.session_view import artifact_check
from pypsa_app.backend.services.agent.stage import study_stage
from pypsa_app.backend.services.reports.project_report import project_report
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
          card: some-carrier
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


def _stage(turn: _Turn) -> Stage:
    """The study's current stage, the one the write tools judge at."""
    return study_stage(turn.db, turn.session.project, turn.session.id)


def _put(turn: _Turn, name: str, content: str) -> _Reply:
    return _reply(
        lambda: ArtifactVerdict(
            name=name,
            verdict=write_artifact(
                turn.access, turn.session, name, content, _stage(turn)
            ),
        )
    )


def _edit(turn: _Turn, name: str, old_string: str, new_string: str) -> _Reply:
    return _reply(
        lambda: ArtifactVerdict(
            name=name,
            verdict=edit_artifact(
                turn.access,
                turn.session,
                name,
                old_string,
                new_string,
                _stage(turn),
            ),
        )
    )


def _check(turn: _Turn, stage: Stage | None = None) -> _Reply:
    """The check at `stage`, the study's current one when None (what the
    check tool defaults to)."""

    def call() -> AgentArtifactCheckResponse:
        return artifact_check(
            turn.db, turn.session, stage if stage is not None else _stage(turn)
        )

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


def test_put_bundle_surfaces_staging_findings_at_write_time(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)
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

    r = _put(turn, "bundle.yaml", staged)

    assert r.status_code == 200, r.text
    codes = {f["code"] for f in r.json()["verdict"]["findings"]}
    # staging.py: a diff where a whole file belongs, the payload staged, and
    # no checkout to compare new paths against.
    assert {"diff-payload", "submission-staged", "no-model-checkout"} <= codes


def test_edit_ambiguous_old_string_is_422(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)
    _put(turn, "specs.yaml", "line one\nline one\n")

    r = _edit(turn, "specs.yaml", "line one", "line two")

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
    _put(turn, "specs.yaml", "hello world\n")

    r = _edit(turn, "specs.yaml", "hello", "goodbye")

    assert r.status_code == 200, r.text
    assert (
        session_dir(project, session.id) / "specs.yaml"
    ).read_text() == "goodbye world\n"


def test_edit_a_bundle_persists_and_returns_its_verdict(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, session = _turn(db, user, project)
    _put(turn, "bundle.yaml", _BUNDLE_TEXT)

    r = _edit(turn, "bundle.yaml", "test problem", "other problem")

    assert r.status_code == 200, r.text
    assert (
        "other problem"
        in (session_dir(project, session.id) / "bundle.yaml").read_text()
    )


def test_specs_is_readable_and_writable_on_an_unmaterialized_provisioned_project(
    db: Session,
) -> None:
    """No clone has ever been materialized, but the session dir (created at
    session-create) is all specs.yaml needs."""
    user = add_user(db)
    project = _add_project(db, user)
    turn, session = _turn(db, user, project)

    r = _get(turn, "specs.yaml")

    assert r.status_code == 200, r.text

    r = _put(turn, "specs.yaml", "hello\n")

    assert r.status_code == 200, r.text
    assert (session_dir(project, session.id) / "specs.yaml").read_text() == "hello\n"


def _bundle_run(db: Session, project: Project, session, status: RunStatus) -> Run:
    """A run of the session's first bundle submission at `status`."""
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        agent_session_id=session.id,
        workflow="https://example.invalid/wf",
        configfile=submission_file_relpath(session.id, 1, "config.yaml"),
        kind="bundle",
        status=status,
    )
    db.add(run)
    db.commit()
    return run


def test_check_at_scoping_scaffolds_specs_and_passes(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, session = _turn(db, user, project)

    r = _check(turn, "scoping")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stage"] == "scoping"
    assert body["run_prefixes"] == []
    assert body["passed"] is True
    assert "report" not in body
    assert not any(f["level"] == "fail" for f in body["specs"]["findings"])
    assert (session_dir(project, session.id) / "specs.yaml").is_file()


def test_check_in_a_fresh_session_defaults_to_scoping(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)

    r = _check(turn)

    assert r.status_code == 200, r.text
    assert r.json()["stage"] == "scoping"


def test_check_at_pre_bundle_on_scaffold_fails_missing_slots(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)

    r = _check(turn, "pre-bundle")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["passed"] is False
    specs_fail_codes = {
        f["code"] for f in body["specs"]["findings"] if f["level"] == "fail"
    }
    assert "key-missing" in specs_fail_codes


def test_check_with_passing_specs_is_pre_bundle(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)
    assert _put(turn, "specs.yaml", GOOD_SPECS).status_code == 200

    body = _check(turn).json()

    assert body["stage"] == "pre-bundle"
    assert body["passed"] is True


def test_check_post_oracle_lists_the_settled_runs(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, session = _turn(db, user, project)
    run = _bundle_run(db, project, session, RunStatus.COMPLETED)

    r = _check(turn, "post-oracle")

    assert r.status_code == 200, r.text
    assert r.json()["run_prefixes"] == [str(run.id)]


def test_a_settled_bundle_run_makes_the_study_post_oracle(db: Session) -> None:
    """A failed run settles the submission too: it is diagnosed post-oracle."""
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, session = _turn(db, user, project)
    run = _bundle_run(db, project, session, RunStatus.FAILED)

    body = _check(turn).json()

    assert body["stage"] == "post-oracle"
    assert body["run_prefixes"] == [str(run.id)]


def test_check_post_oracle_without_bundle_run_has_no_run_prefixes(
    db: Session,
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    turn, _session = _turn(db, user, project)

    r = _check(turn, "post-oracle")

    assert r.status_code == 200, r.text
    assert r.json()["run_prefixes"] == []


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
    turn, _session = _turn(db, user, project)

    assert _get(turn, "report.md").status_code == 422
    assert _put(turn, "report.md", "x\n").status_code == 422
    assert _edit(turn, "report.md", "a", "b").status_code == 422
    assert project_report(db, project) is None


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
