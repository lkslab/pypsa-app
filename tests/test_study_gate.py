"""The study gate: one verdict over the draft, the specs and the workflow checkout."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    Study,
    StudyRun,
    User,
)
from pypsa_app.backend.services.study.gate import gate
from tests.helpers.knowledge import FIXTURE_TREE
from tests.helpers.settings import settings_override
from tests.helpers.study import (
    CHANGE_KEY,
    CORE_SPECS,
    FIXTURE_URL,
    GOOD_SPECS,
    MODEL,
    bundle_doc,
    fail_codes,
    local_git_repo,
    registered_project,
    settle_all,
    study_for,
    study_run,
)

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.study import Verdict

SCHEMA = {
    "type": "object",
    "properties": {
        "renewable": {
            "type": "object",
            "properties": {
                "onwind": {
                    "type": "object",
                    "properties": {"capacity_per_sqkm": {"type": "number"}},
                }
            },
        }
    },
}
SPECS_CITATION = {"book": "specs", "card": "extraction", "rung": "L0"}


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(mode="server", knowledge_dir=str(FIXTURE_TREE))


def _study(
    db: Session,
    tmp_path: Path,
    bundle: dict[str, Any] | None,
    *,
    workflow_url: str | None = None,
    specs: dict[str, Any] | None = None,
) -> tuple[Project, Study]:
    """A study with `specs` and `bundle` on a registered project; the workflow is
    the profiled pypsa-eur one unless a `workflow_url` says otherwise."""
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    if workflow_url is None:
        project = registered_project(db, user, repo)
    else:
        project = registered_project(db, user, repo, workflow_url=workflow_url)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    study = settle_all(
        db, study_for(db, session), GOOD_SPECS if specs is None else specs
    )
    study.bundle = bundle
    db.commit()
    return project, study


def _codes(verdict: Verdict, level: str) -> list[str]:
    return [f.code for f in verdict.findings if f.level == level]


def test_a_bundle_citing_a_settled_specs_key_passes_unprofiled_with_citations_skipped(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    bundle = bundle_doc(model="workflow", justified_by=SPECS_CITATION)
    project, study = _study(
        db, tmp_path, bundle, workflow_url=FIXTURE_URL, specs=CORE_SPECS
    )

    gated = gate(db, study, project)

    assert gated.profile is None
    assert gated.bundle is not None
    assert not gated.verdict.failed, gated.verdict.fail_lines()
    assert "citation-skip" in _codes(gated.verdict, "skip")


def test_a_profiled_project_fails_a_missing_citation(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    cited = {"book": "generation_conversion", "card": "nope", "rung": "L1"}
    project, study = _study(db, tmp_path, bundle_doc(justified_by=cited))

    verdict = gate(db, study, project).verdict

    assert fail_codes(verdict) == ["citation-unresolvable"]


def test_a_profiled_project_passes_a_cited_carrier_at_l1(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, study = _study(db, tmp_path, bundle_doc())

    gated = gate(db, study, project)

    assert gated.profile is not None
    assert not gated.verdict.failed, gated.verdict.fail_lines()
    assert "lever-match" in _codes(gated.verdict, "pass")


def test_a_named_knowledge_model_with_no_checkout_skips_every_citation(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Settings rejects a KNOWLEDGE_DIR without topics/, so use the bundled tree with
    # its root missing.
    settings_override(knowledge_dir=None)
    monkeypatch.setattr(settings_module, "KNOWLEDGE_ROOT", tmp_path / "absent")
    project, study = _study(db, tmp_path, bundle_doc())

    verdict = gate(db, study, project).verdict

    assert not verdict.failed, verdict.fail_lines()
    assert "citation-skip" in _codes(verdict, "skip")


def test_a_key_absent_from_the_workflow_schema_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, study = _study(db, tmp_path, bundle_doc(key="renewable.onwind.bogus"))
    (Path(project.path) / "config" / "schema.default.json").write_text(
        json.dumps(SCHEMA)
    )

    verdict = gate(db, study, project).verdict

    assert "key-not-in-schema" in fail_codes(verdict)


def test_a_key_the_schema_admits_passes_the_schema_check(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, study = _study(db, tmp_path, bundle_doc(key=CHANGE_KEY))
    (Path(project.path) / "config" / "schema.default.json").write_text(
        json.dumps(SCHEMA)
    )

    verdict = gate(db, study, project).verdict

    assert not verdict.failed, verdict.fail_lines()


def test_a_bundle_model_differing_from_the_workflow_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, study = _study(
        db, tmp_path, bundle_doc(), workflow_url=FIXTURE_URL, specs=CORE_SPECS
    )

    verdict = gate(db, study, project).verdict

    assert "model-mismatch" in fail_codes(verdict)
    assert f"bundle model '{MODEL}' but the project's workflow is 'workflow'" in (
        verdict.fail_lines()
    )


def test_the_second_submission_needs_a_trigger_naming_a_prior_run(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, study = _study(db, tmp_path, bundle_doc())
    prior = study_run(db, study=study).id

    missing = gate(db, study, project).verdict
    study.bundle = bundle_doc(
        trigger={"kind": "refinement", "prior_run_id": str(prior)}
    )
    db.commit()
    named = gate(db, study, project).verdict

    assert "trigger-missing" in fail_codes(missing)
    assert not named.failed, named.fail_lines()


def test_no_draft_is_bundle_missing(app: FastAPI, db: Session, tmp_path: Path) -> None:
    project, study = _study(db, tmp_path, None)

    gated = gate(db, study, project)

    assert gated.bundle is None
    assert fail_codes(gated.verdict) == ["bundle-missing"]


def test_a_draft_that_no_longer_validates_gives_schema_fails(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    doc = bundle_doc()
    doc["changes"][0]["kind"] = "code"
    project, study = _study(db, tmp_path, doc)

    gated = gate(db, study, project)

    assert gated.bundle is None
    assert set(fail_codes(gated.verdict)) == {"schema"}


def test_failing_specs_fail_the_gate(app: FastAPI, db: Session, tmp_path: Path) -> None:
    specs = {k: v for k, v in GOOD_SPECS.items() if k != "foresight"}
    project, study = _study(db, tmp_path, bundle_doc(), specs=specs)

    verdict = gate(db, study, project).verdict

    assert "key-missing" in fail_codes(verdict)


def test_an_unsettled_specs_citation_fails_on_a_profiled_project(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    cited = {"book": "specs", "card": "assumptions", "rung": "L0"}
    project, study = _study(db, tmp_path, bundle_doc(justified_by=cited))

    verdict = gate(db, study, project).verdict

    assert fail_codes(verdict) == ["specs-key-unsettled"]


def test_the_gate_writes_nothing(app: FastAPI, db: Session, tmp_path: Path) -> None:
    project, study = _study(db, tmp_path, bundle_doc())
    before = study.updated_at

    gate(db, study, project)
    db.refresh(study)

    assert study.updated_at == before
    assert db.scalars(select(StudyRun)).all() == []
