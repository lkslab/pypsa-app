"""Cancelling a user's runs when their hard wallet is overdrawn."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from sqlalchemy import select

from pypsa_app.backend import jobs
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.services.metering import overdraft
from pypsa_app.backend.services.runs.status import (
    REASON_BUDGET,
    TERMINAL_STATUSES,
    transition,
)

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.runs.callback import PendingCallback

logger = logging.getLogger(__name__)


@dataclass
class SoftWarning:
    """Held by one monitor so a soft overdraft is logged once, not every interval."""

    logged: bool = False


class Settled(NamedTuple):
    """A run settled CANCELLED here, its backend job still to stop."""

    run_id: uuid.UUID
    callback: PendingCallback | None


def cancel_for_budget(db: Session, user_id: uuid.UUID) -> list[Settled]:
    """Cancel every non-terminal run of the user with the budget reason, committed.

    Runs a worker holds only get the cancel flag, the rest are returned settled.
    """
    run_ids = db.scalars(
        select(Run.id).where(
            Run.user_id == user_id, Run.status.not_in(TERMINAL_STATUSES)
        )
    ).all()
    settled: list[Settled] = []
    for run_id in run_ids:
        target = jobs.request_cancel(db, "run", run_id, reason=REASON_BUDGET)
        if target.held:
            continue
        won = transition(db, run_id, RunStatus.CANCELLED, reason=REASON_BUDGET)
        if won is not None:
            settled.append(Settled(run_id, won.callback))
    db.commit()
    return settled


def enforce_wallet(
    db: Session, user_id: uuid.UUID, warning: SoftWarning
) -> list[Settled]:
    """Cancel the user's runs on a hard overdraft, warn on a soft one."""
    state = overdraft(db, user_id)
    if state == "hard":
        return cancel_for_budget(db, user_id)
    if state == "soft" and not warning.logged:
        logger.warning("user %s is overdrawn on a soft wallet", user_id)
        warning.logged = True
    return []
