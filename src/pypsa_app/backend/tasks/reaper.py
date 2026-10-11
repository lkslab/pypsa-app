"""The reaper: settle rows whose owner stopped heartbeating.

Turns and monitors are owned by api instances; a report cell run is a detached
agent job whose own pushes keep its row's heartbeat fresh, so a stale heartbeat
(or a run past its backstop) settles it. One pass per tick, under an advisory
lock so one instance sweeps at a time.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import delete

from pypsa_app.backend.claims import SweepLock, db_now, try_advisory_xact_lock
from pypsa_app.backend.database import new_session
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

    @property
    def total(self) -> int:
        return self.turns + self.claims + self.report_runs + self.instances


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
        db.commit()
    result = ReapResult(turns, claims, report_runs, instances)
    if result.total:
        logger.info(
            "Reaped rows of stopped instances: %d turn(s), %d claim(s), "
            "%d report run(s), %d instance row(s)",
            turns,
            claims,
            report_runs,
            instances,
        )
    return result


__all__ = ["ReapResult", "reap"]
