"""The study's end: a passed submission imports its solved networks and hands
the session to the main agent.

A session runs the study consultant only while its `active_agent` is
`study`; the main agent (Bob, `agents/bob.md`) handles every other turn. The study ends
itself here rather than on the model's say-so: once a submission settles with
every scenario passed and a solved network, each network is promoted into the
project (a `Network` row with `source_run_id`), the active agent is cleared, and the
resume turn already runs as the main agent. Anything short of that (a failed
verdict, a scenario whose only network is `prepared`, a promotion that fails)
leaves the study active so the consultant's post-oracle failure path reports
it. User activation stays one-way; only this module ends a study.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from agent.contract import STUDY_AGENT
from pypsa_app.backend.services.networks.importer import commit_imported_network
from pypsa_app.backend.services.projects.workdir import promote_network

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Run
    from pypsa_app.backend.services.agent.bundle import SettledBundleRun

logger = logging.getLogger(__name__)

HANDOVER_LINE = (
    "The study is complete: networks {names} imported into the project; "
    "this session is now handled by the main agent."
)
UNSOLVED_LINE = "Scenarios without a solved network: {names}; the study stays open."
PROMOTE_FAILED_LINE = (
    "[FAIL] promote-failed: {path}: the solved network could not be imported; "
    "the study stays active."
)


def complete_study(db: Session, run: Run, settled: SettledBundleRun) -> str | None:
    """Promote every solved network of a passed submission and end the study.

    Returns the line to append to the resume text, or None when there is
    nothing to hand over: the session is not in the study, or the settlement
    is missing or did not pass. Never raises past a promotion failure; the
    resume must reach the chat whatever happens here.
    """
    session = run.agent_session
    if session is None or session.active_agent != STUDY_AGENT:
        return None
    settlement = settled.settlement
    if settlement is None or settlement.verdict != "pass" or not settlement.results:
        return None

    unsolved = [
        result.name
        for result in settlement.results
        if result.network_stage != "solved" or result.network_path is None
    ]
    if unsolved:
        return UNSOLVED_LINE.format(names=", ".join(unsolved))

    names: list[str] = []
    for result in settlement.results:
        path = result.network_path or ""
        try:
            network = promote_network(db, session.project, path, run)
            commit_imported_network(db, network)
        except Exception:
            logger.warning(
                "Study handover: promotion failed for run %s",
                run.id,
                exc_info=True,
                extra={"run_id": str(run.id), "path": path},
            )
            db.rollback()
            return PROMOTE_FAILED_LINE.format(path=path)
        names.append(f"{result.name}: {network.name or path} ({network.id})")

    session.active_agent = None
    db.commit()
    logger.info(
        "Study handed over to the main agent",
        extra={"session_id": str(session.id), "run_id": str(run.id)},
    )
    return HANDOVER_LINE.format(names=", ".join(names))
