"""Per-run bearer tokens for the store plugin, minted at submit."""

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import Run
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.settings import settings


@dataclass(frozen=True)
class RunGrant:
    """What a valid run token authorises: writes on behalf of one run."""

    run_id: uuid.UUID
    project_id: uuid.UUID | None


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def mint_run_token(db: Session, run_id: uuid.UUID) -> str:
    """Create a token for the run, flush only its hash and return the plaintext."""
    run = db.get(Run, run_id)
    if run is None:
        msg = f"run {run_id} does not exist"
        raise LookupError(msg)
    token = secrets.token_urlsafe(32)
    run.store_token_hash = _digest(token)
    db.flush()
    return token


def resolve_run_token(db: Session, token: str, *, now: datetime) -> RunGrant | None:
    """The grant for a token, or None when it is unknown or expired.

    A token lives while its run is not terminal and for ``run_token_grace``
    seconds after the run completes. A run whose snapshot is still unpublished
    keeps its token, so a late retry of the proposal still lands.
    """
    run = db.scalar(select(Run).where(Run.store_token_hash == _digest(token)))
    if run is None:
        return None
    if run.status in TERMINAL_STATUSES and run.published is not False:
        if run.completed_at is None:
            return None
        if run.completed_at + timedelta(seconds=settings.run_token_grace) < now:
            return None
    return RunGrant(run_id=run.id, project_id=run.project_id)
