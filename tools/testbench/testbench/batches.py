"""Batch membership: which eval batch/interview/status owns a session.

Read straight from the evals results directory (`results_dir/<batch>/<interview>/
outcome.json`), not from any query the app or the store answers, since a
batch's outcome is testbench's own evidence file, not app or span state.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from uuid import UUID  # noqa: TC003 - pydantic needs it for the field below

from pydantic import BaseModel, ValidationError

if TYPE_CHECKING:
    from pathlib import Path


class Membership(BaseModel):
    """One session's eval batch membership: which batch, interview, outcome."""

    batch: str
    interview: str
    status: str


class _OutcomeIdentity(BaseModel):
    """The two `outcome.json` fields `batch_index` needs, validated in isolation."""

    session_id: UUID | None
    status: str


def batch_index(results_dir: Path) -> dict[str, Membership]:
    """Scan `results_dir/*/*/outcome.json`, keyed by each outcome's session_id.

    A missing results directory yields an empty index (globbing a nonexistent
    path is simply empty, no error); a file that can't be read, isn't valid
    JSON, or doesn't carry the fields above is skipped rather than failing
    the whole scan - a results directory can hold files testbench didn't write,
    or an interview whose session was never created.
    """
    index: dict[str, Membership] = {}
    for outcome_path in results_dir.glob("*/*/outcome.json"):
        try:
            raw = json.loads(outcome_path.read_text())
            identity = _OutcomeIdentity.model_validate(raw)
        except (FileNotFoundError, json.JSONDecodeError, ValidationError):
            continue
        if identity.session_id is None:
            continue
        index[str(identity.session_id)] = Membership(
            batch=outcome_path.parent.parent.name,
            interview=outcome_path.parent.name,
            status=identity.status,
        )
    return index
