"""The study edit services: settle and drop specs, write the draft, check it all."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from pypsa_app.backend.errors import ForbiddenError, UnprocessableError
from pypsa_app.backend.models import AgentSession, Project, ProjectRole, Study, User
from pypsa_app.backend.schemas.study import Bundle
from pypsa_app.backend.services.study import edit
from tests.support.knowledge import FIXTURE_TREE
from tests.support.study import (
    GOOD_SPECS,
    bundle_doc,
    local_git_repo,
    registered_project,
    settle_all,
    study_for,
)
from tests.support.users import editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Applied on both database legs, so `db`-only tests run in this mode too."""
    return {
        "mode": "server",
        "knowledge_dir": str(FIXTURE_TREE),
        "default_workflow": "alpha",
    }


@pytest.fixture
def env(
    db: Session, tmp_path: Path
) -> tuple[Session, User, Project, AgentSession, Study]:
    user = db.scalar(select(User).where(User.username == "system"))
    project = registered_project(db, user, local_git_repo(tmp_path))
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return db, user, project, session, study_for(db, session)


def _bundle(**kwargs: Any) -> Bundle:
    return Bundle.model_validate(bundle_doc(**kwargs))


def test_settle_spec_persists_a_legal_entry_and_returns_the_stage(env) -> None:
    db, user, project, session, study = env

    result = edit.settle_spec(
        db, editor_access(project, user), session, "question", "How cheap?", "verbatim"
    )

    assert result.stage == "scoping"
    assert result.specs["question"].value == "How cheap?"
    assert result.specs["question"].why == "verbatim"
    assert not result.verdict.failed
    db.expire_all()
    assert study.specs == {"question": {"value": "How cheap?", "why": "verbatim"}}


def test_settling_the_last_pre_bundle_key_advances_the_stage(env) -> None:
    db, user, project, session, study = env
    settle_all(db, study, {k: v for k, v in GOOD_SPECS.items() if k != "policy"})
    policy = GOOD_SPECS["policy"]

    result = edit.settle_spec(
        db,
        editor_access(project, user),
        session,
        "policy",
        policy["value"],
        policy["why"],
    )

    assert result.stage == "pre-bundle"
    assert set(result.specs) == set(GOOD_SPECS)
    assert not result.verdict.failed, result.verdict.fail_lines()


def test_settling_a_key_again_replaces_it(env) -> None:
    db, user, project, session, study = env
    access = editor_access(project, user)

    edit.settle_spec(db, access, session, "question", "one", "first")
    edit.settle_spec(db, access, session, "question", "two", "second")

    db.expire_all()
    assert study.specs == {"question": {"value": "two", "why": "second"}}


@pytest.mark.parametrize(
    ("key", "value", "why", "code"),
    [
        ("no_such_key", "x", "because", "key-unknown"),
        ("foresight", "bogus", "because", "key-shape"),
        ("question", "How cheap?", " ".join(["word"] * 30), "why-too-long"),
        ("question", "How cheap?", "", "why-missing"),
    ],
    ids=["unknown-key", "illegal-shape", "long-why", "no-why"],
)
def test_settle_spec_refuses_without_persisting(
    env, key: str, value: Any, why: str, code: str
) -> None:
    db, user, project, session, study = env

    with pytest.raises(UnprocessableError, match=code):
        edit.settle_spec(db, editor_access(project, user), session, key, value, why)

    db.expire_all()
    assert study.specs == {}


def test_drop_spec_removes_a_settled_key(env) -> None:
    db, user, project, session, study = env
    settle_all(
        db, study, {"question": GOOD_SPECS["question"], "model": GOOD_SPECS["model"]}
    )

    result = edit.drop_spec(db, editor_access(project, user), session, "model")

    assert set(result.specs) == {"question"}
    db.expire_all()
    assert set(study.specs) == {"question"}


def test_drop_spec_refuses_an_unsettled_key(env) -> None:
    db, user, project, session, _study = env

    with pytest.raises(UnprocessableError, match="not settled"):
        edit.drop_spec(db, editor_access(project, user), session, "question")


def test_write_bundle_stores_a_passing_draft_and_returns_its_verdict(env) -> None:
    db, user, project, session, study = env
    settle_all(db, study)

    verdict = edit.write_bundle(db, editor_access(project, user), session, _bundle())

    assert not verdict.failed, verdict.fail_lines()
    db.expire_all()
    assert study.bundle == _bundle().model_dump(mode="json")


def test_write_bundle_persists_a_failing_draft_and_returns_its_findings(env) -> None:
    db, user, project, session, study = env
    settle_all(db, study)
    cited = {"book": "generation_conversion", "card": "nope", "rung": "L1"}
    draft = _bundle(justified_by=cited)

    verdict = edit.write_bundle(db, editor_access(project, user), session, draft)

    assert [f.code for f in verdict.findings if f.level == "fail"] == [
        "citation-unresolvable"
    ]
    db.expire_all()
    assert study.bundle == draft.model_dump(mode="json")


def test_write_bundle_replaces_the_whole_draft(env) -> None:
    db, user, project, session, study = env
    settle_all(db, study)
    access = editor_access(project, user)

    edit.write_bundle(db, access, session, _bundle(value=4.0))
    edit.write_bundle(db, access, session, _bundle(value=5.0))

    db.expire_all()
    assert [c["value"] for c in study.bundle["changes"]] == [5.0]


def test_check_study_with_no_draft_reports_the_specs_alone(env) -> None:
    db, _user, _project, session, study = env
    settle_all(db, study)

    checked = edit.check_study(db, session)

    assert checked.stage == "pre-bundle"
    assert checked.bundle is None
    assert checked.passed is True
    assert not checked.specs.failed


def test_check_study_reports_stage_both_verdicts_and_passed(env) -> None:
    db, user, project, session, study = env
    settle_all(db, study)
    access = editor_access(project, user)
    edit.write_bundle(db, access, session, _bundle())

    ok = edit.check_study(db, session)
    edit.write_bundle(
        db,
        access,
        session,
        _bundle(
            justified_by={"book": "generation_conversion", "card": "nope", "rung": "L1"}
        ),
    )
    bad = edit.check_study(db, session)

    assert (ok.stage, ok.passed) == ("pre-bundle", True)
    assert ok.bundle is not None
    assert not ok.bundle.failed
    assert (bad.stage, bad.passed) == ("pre-bundle", False)
    assert bad.bundle is not None
    assert bad.bundle.failed
    assert not bad.specs.failed


def test_check_study_fails_on_specs_at_scoping(env) -> None:
    db, _user, _project, session, study = env
    study.specs = {"question": {"value": "", "why": "verbatim"}}
    db.commit()

    checked = edit.check_study(db, session)

    assert checked.stage == "scoping"
    assert checked.specs.failed
    assert checked.passed is False


def test_check_study_without_a_study_is_a_clean_scoping_check(env) -> None:
    db, _user, _project, session, study = env
    db.delete(study)
    db.commit()

    checked = edit.check_study(db, session)

    assert (checked.stage, checked.bundle, checked.passed) == ("scoping", None, True)


@pytest.mark.parametrize("role", [ProjectRole.VIEWER])
def test_a_viewer_is_refused_every_write(env, role: ProjectRole) -> None:
    db, user, project, session, _study = env
    viewer = editor_access(project, user, role=role)

    with pytest.raises(ForbiddenError):
        edit.settle_spec(db, viewer, session, "question", "x", "y")
    with pytest.raises(ForbiddenError):
        edit.drop_spec(db, viewer, session, "question")
    with pytest.raises(ForbiddenError):
        edit.write_bundle(db, viewer, session, _bundle())
