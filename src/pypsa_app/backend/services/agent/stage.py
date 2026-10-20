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
from pypsa_app.backend.services.projects.workflow import effective_profile
from pypsa_app.backend.workdir.workdir import session_dir

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession
    from pypsa_app.backend.referee.verdict import Stage

SETTLED = (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CRASHED)


def latest_bundle_run_id(
    db: Session, session_id: uuid.UUID, statuses: Sequence[RunStatus]
) -> str | None:
    """The session's newest bundle run id with one of `statuses`, or None.

    `SETTLED` selects the runs that count for the stage, completed alone the
    one that backs a post-oracle check (``run_prefix``).
    """
    run = db.scalars(
        select(Run)
        .where(
            Run.agent_session_id == session_id,
            Run.kind == "bundle",
            Run.status.in_(statuses),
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
    if latest_bundle_run_id(db, session.id, SETTLED) is not None:
        return "post-oracle"
    if not check_specs(
        session_dir(session.project, session.id),
        "pre-bundle",
        effective_profile(session.project),
    ).failed:
        return "pre-bundle"
    return "scoping"
