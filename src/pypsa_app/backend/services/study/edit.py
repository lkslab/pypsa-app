"""Writes to the open study: settling specs, the bundle draft, and the checks.

Each writer opens with the editor requirement and commits. A refusal raises
before anything persists, except `write_bundle`, which stores the draft even
when it fails so the next write can fix it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.study import (
    Bundle,
    SpecsEntry,
    SpecsResult,
    StudyCheck,
    Verdict,
)
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.projects.workflow import effective_profile
from pypsa_app.backend.services.study.gate import gate
from pypsa_app.backend.services.study.lifecycle import open_study, open_study_of
from pypsa_app.backend.services.study.specs import check_specs, entry_error
from pypsa_app.backend.services.study.stage import study_stage

if TYPE_CHECKING:
    from typing import Any

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Study
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.workflows.profile import WorkflowProfile


def _result(db: Session, study: Study, profile: WorkflowProfile | None) -> SpecsResult:
    """The study's specs and their verdict at the stage the write left it in."""
    specs = study.specs or {}
    stage = study_stage(db, study, profile)
    return SpecsResult(
        stage=stage,
        specs={key: SpecsEntry.model_validate(entry) for key, entry in specs.items()},
        verdict=check_specs(specs, stage, profile),
    )


def settle_spec(
    db: Session,
    access: Access,
    session: AgentSession,
    key: str,
    value: Any,
    why: str,
) -> SpecsResult:
    """Settle one key with the agreed value and its reason.

    A key or entry the specs vocabulary refuses raises `UnprocessableError`
    carrying the fail lines, and nothing persists.
    """
    require(access, ProjectRole.EDITOR)
    profile = effective_profile(access.project)
    entry = SpecsEntry(value=value, why=why).model_dump(mode="json")
    refusal = entry_error(key, entry, profile)
    if refusal:
        raise UnprocessableError(
            Verdict(checker="specs", findings=refusal).fail_lines()
        )
    study = open_study(db, session)
    study.specs = {**(study.specs or {}), key: entry}
    db.commit()
    return _result(db, study, profile)


def drop_spec(
    db: Session, access: Access, session: AgentSession, key: str
) -> SpecsResult:
    """Retract one settled key. An unsettled key raises `UnprocessableError`."""
    require(access, ProjectRole.EDITOR)
    study = open_study(db, session)
    specs = dict(study.specs or {})
    if key not in specs:
        msg = f"'{key}' is not settled, nothing to drop"
        raise UnprocessableError(msg)
    del specs[key]
    study.specs = specs
    db.commit()
    return _result(db, study, effective_profile(access.project))


def write_bundle(
    db: Session, access: Access, session: AgentSession, bundle: Bundle
) -> Verdict:
    """Store `bundle` as the study's draft and return the gate's verdict on it.

    The draft persists on a failing verdict, so the model can fix it.
    """
    require(access, ProjectRole.EDITOR)
    study = open_study(db, session)
    study.bundle = bundle.model_dump(mode="json")
    db.commit()
    return gate(db, study, access.project).verdict


def check_study(db: Session, session: AgentSession) -> StudyCheck:
    """Every check at the study's current stage. Read-only."""
    study = open_study_of(db, session.id)
    profile = effective_profile(session.project)
    if study is None:
        specs = check_specs({}, "scoping", profile)
        return StudyCheck(stage="scoping", specs=specs, bundle=None, passed=True)
    stage = study_stage(db, study, profile)
    specs = check_specs(study.specs or {}, stage, profile)
    bundle = (
        gate(db, study, session.project).verdict if study.bundle is not None else None
    )
    passed = not specs.failed and (bundle is None or not bundle.failed)
    return StudyCheck(stage=stage, specs=specs, bundle=bundle, passed=passed)


__all__ = ["check_study", "drop_spec", "settle_spec", "write_bundle"]
