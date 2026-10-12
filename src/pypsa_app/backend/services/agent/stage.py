"""Where a session's study stands, read off its artifacts and runs.

The referee's three stages (scoping, pre-bundle, post-oracle) are inputs to
its checks; this module is the one place that derives which of them a
session is in, so the turn payload, the artifact routes and the observer
views all agree. Nothing here is a judgment the model makes: a study is
post-oracle once a whole bundle submission has settled, pre-bundle once
every key the pre-bundle specs check requires is settled, and scoping
until then.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.kernel.workdir import session_dir
from pypsa_app.backend.referee.specs import check_specs
from pypsa_app.backend.services.agent.bundle import latest_settled_submission
from pypsa_app.backend.services.projects.workflow import effective_profile

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Project
    from pypsa_app.backend.referee.verdict import Stage


def study_stage(db: Session, project: Project, session_id: uuid.UUID) -> Stage:
    """The stage the session's study is in.

    A session is post-oracle once every run of a bundle submission reached a
    terminal status, pass or fail: a failed scenario is diagnosed there, and
    a submission still running neither advances the stage nor hides an
    earlier settled one. The specs check is the referee's
    own, so a missing or unparsable specs, and its rule that an explicit
    null emissions target counts as settled, read the same way here as in
    the checks. `session_dir` is pure path math, so an unmaterialized
    project simply reads as scoping.
    """
    if latest_settled_submission(db, session_id) is not None:
        return "post-oracle"
    if not check_specs(
        session_dir(project, session_id), "pre-bundle", effective_profile(project)
    ).failed:
        return "pre-bundle"
    return "scoping"


def session_stage(db: Session, session: AgentSession) -> Stage:
    """`study_stage` for a session, scoping without a project."""
    project = session.project
    if project is None:
        return "scoping"
    return study_stage(db, project, session.id)
