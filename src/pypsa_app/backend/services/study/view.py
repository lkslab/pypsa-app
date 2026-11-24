"""The open study as the chat pane reads it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.agent import SessionStudyResponse, StudyView
from pypsa_app.backend.schemas.study import BundleReview
from pypsa_app.backend.services.projects.workflow import effective_profile
from pypsa_app.backend.services.study.lifecycle import open_study_of
from pypsa_app.backend.services.study.review import bundle_hash
from pypsa_app.backend.services.study.stage import study_stage

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession


def session_study(db: Session, session: AgentSession) -> SessionStudyResponse:
    """The session's open study with its review, null without one."""
    return SessionStudyResponse(study=study_view(db, session))


def study_view(db: Session, session: AgentSession) -> StudyView | None:
    """The session's open study with its review, or None without one."""
    study = open_study_of(db, session.id)
    if study is None:
        return None
    review = None if study.review is None else BundleReview.model_validate(study.review)
    return StudyView(
        id=study.id,
        stage=study_stage(db, study, effective_profile(session.project)),
        specs=study.specs or {},
        bundle=study.bundle,
        review=review,
        review_current=review is not None
        and study.review_bundle_hash == bundle_hash(study.bundle),
    )
