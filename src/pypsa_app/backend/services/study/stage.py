"""Where a study stands, read off its row.

Post-oracle once a submitted run has settled, pre-bundle once the pre-bundle
specs check passes, else scoping.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import StudyRun
from pypsa_app.backend.services.projects.workflow import effective_profile
from pypsa_app.backend.services.study.lifecycle import open_study_of
from pypsa_app.backend.services.study.specs import check_specs

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Study
    from pypsa_app.backend.schemas.study import Stage
    from pypsa_app.backend.workflows.profile import WorkflowProfile


def study_stage(db: Session, study: Study, profile: WorkflowProfile | None) -> Stage:
    """The stage `study` is in."""
    settled = db.scalar(
        select(StudyRun.run_id)
        .where(StudyRun.study_id == study.id, StudyRun.verdict.is_not(None))
        .limit(1)
    )
    if settled is not None:
        return "post-oracle"
    if not check_specs(study.specs or {}, "pre-bundle", profile).failed:
        return "pre-bundle"
    return "scoping"


def session_stage(db: Session, session: AgentSession) -> Stage:
    """The stage of the session's open study, scoping when it has none."""
    study = open_study_of(db, session.id)
    if study is None:
        return "scoping"
    return study_stage(db, study, effective_profile(session.project))


__all__ = ["session_stage", "study_stage"]
