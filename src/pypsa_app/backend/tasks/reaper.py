"""The reaper: settle rows whose owner stopped renewing, prune finished jobs."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import delete

from pypsa_app.backend import jobs
from pypsa_app.backend.database import (
    SweepLock,
    db_now,
    new_session,
    try_advisory_xact_lock,
)
from pypsa_app.backend.liveness import STALE_AFTER, current_instance_id
from pypsa_app.backend.models import Instance
from pypsa_app.backend.services.agent.monitors import reap_stale_claims
from pypsa_app.backend.services.agent.status import reap_stale_turns
from pypsa_app.backend.services.reports.cell_runs import reap_stale_report_runs

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReapResult:
    """Rows settled in one pass, per kind."""

    turns: int = 0
    claims: int = 0
    report_runs: int = 0
    instances: int = 0
    pruned: int = 0

    @property
    def total(self) -> int:
        return (
            self.turns + self.claims + self.report_runs + self.instances + self.pruned
        )


def reap() -> ReapResult:
    """Run one reaper pass, or return zeros while another instance holds the lock."""
    with new_session() as db:
        if not try_advisory_xact_lock(db, SweepLock.REAPER):
            return ReapResult()
        turns = reap_stale_turns(db)
        claims = reap_stale_claims(db)
        report_runs = reap_stale_report_runs(db)
        # Owner columns carry no foreign key, so row order does not matter.
        instances = db.execute(
            delete(Instance).where(
                Instance.heartbeat_at < db_now(-STALE_AFTER),
                Instance.id != current_instance_id(),
            )
        ).rowcount  # type: ignore[attr-defined]
        pruned = jobs.prune(db)
        db.commit()
    result = ReapResult(turns, claims, report_runs, instances, pruned)
    if result.total:
        logger.info(
            "Reaped %d turn(s) and %d claim(s) of stopped instances, "
            "%d report run(s) whose lease lapsed, %d instance row(s), "
            "%d old job/task row(s)",
            turns,
            claims,
            report_runs,
            instances,
            pruned,
        )
    return result


__all__ = ["ReapResult", "reap"]
