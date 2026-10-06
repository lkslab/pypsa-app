"""Where a session's study stands, read off its specs and bundle runs.

The one place that derives which referee stage a session is in, so the turn
payload and the artifact routes agree. Post-oracle once a bundle run has
settled, pre-bundle once the pre-bundle specs check passes, else scoping.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.referee.specs import check_specs
from pypsa_app.backend.services.projects.workdir import session_dir

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession
    from pypsa_app.backend.referee.verdict import Stage

_SETTLED = (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CRASHED)


def latest_settled_bundle_run_id(db: Session, session_id: uuid.UUID) -> str | None:
    """The session's newest settled bundle run id, or None without one.

    Settled means completed, failed or crashed. Cancelled and running runs are
    skipped.
    """
    run = db.scalars(
        select(Run)
        .where(
            Run.agent_session_id == session_id,
            Run.kind == "bundle",
            Run.status.in_(_SETTLED),
        )
        .order_by(Run.created_at.desc())
        .limit(1)
    ).first()
    return str(run.id) if run is not None else None


def session_stage(db: Session, session: AgentSession) -> Stage:
    """The stage the session's study is in.

    A missing or unparsable specs.yaml reads as scoping, and nothing is
    scaffolded.
    """
    if latest_settled_bundle_run_id(db, session.id) is not None:
        return "post-oracle"
    if not check_specs(session_dir(session.project, session.id), "pre-bundle").failed:
        return "pre-bundle"
    return "scoping"
