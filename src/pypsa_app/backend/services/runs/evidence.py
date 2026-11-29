"""Renders, recognises and writes a failed job's stored evidence.

`render_*` and `starts_with_*` handle the text in `RunJob.traceback`;
`decide_failure` computes all four failure fields of a job row from the event
and its evidence, and `write_failure` stores them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from pypsa_app.backend.services.runs.cause import Classification, classify

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.models import RunJob
    from pypsa_app.backend.services.runs.cause import SchedulerVerdict

TAIL_HEADER = "== tail of "
VERDICT_HEADER = "== scheduler verdict "


def render_tail(
    path: str,
    tail: str,
    *,
    budget: int,
    size: int | None = None,
    scheduler_log: bool = False,
    scheduler_job_id: str | None = None,
) -> str:
    """A log-tail section, sized by the encoded tail when ``size`` is known."""
    scheduler = f"scheduler job {scheduler_job_id}, " if scheduler_log else ""
    length = (
        f"last {budget} bytes"
        if size is None
        else f"last {len(tail.encode())} of {size} bytes"
    )
    return f"{TAIL_HEADER}{path} ({scheduler}{length}) ==\n{tail}"


def render_verdict(verdict: SchedulerVerdict) -> str:
    """The scheduler verdict section, from `sacct`."""
    return (
        f"{VERDICT_HEADER}(sacct job {verdict.job_id}) ==\n"
        f"State: {verdict.state}\n"
        f"ExitCode: {verdict.exit_code}\n"
        f"Reason: {verdict.reason}"
    )


def join_evidence(parts: Sequence[str]) -> str | None:
    """The stored text of rendered ``parts`` in order, None when there are none."""
    return "\n".join(parts) if parts else None


def starts_with_tail(text: str | None) -> bool:
    """Whether ``text`` opens with a log-tail section."""
    return (text or "").startswith(TAIL_HEADER)


def starts_with_evidence(text: str | None) -> bool:
    """Whether ``text`` opens with a log-tail or a scheduler verdict section."""
    return (text or "").startswith((TAIL_HEADER, VERDICT_HEADER))


@dataclass(frozen=True)
class FailureFields:
    """What a failed job row stores. A None ``classification`` means there was
    nothing to classify, so `cause` and `cause_class` stay as they are."""

    traceback: str | None
    error_message: str
    classification: Classification | None


def decide_failure(
    *,
    exception: str | None,
    message: str,
    parts: Sequence[str],
    traceback: str | None,
    tails: Sequence[str],
    verdict: SchedulerVerdict | None,
) -> FailureFields:
    """A failed job's stored fields.

    ``parts`` are the rendered evidence sections, ``traceback`` the plugin's
    raw traceback and ``tails`` the raw log tails. The cause, when there is
    one, heads the bare ``message``.
    """
    classification = (
        None
        if exception is None and not parts and verdict is None
        else classify(
            exception=exception, traceback=traceback, tails=tails, verdict=verdict
        )
    )
    cause = classification.cause if classification else None
    return FailureFields(
        traceback=join_evidence(parts),
        error_message=f"{cause}\n{message}" if cause else message,
        classification=classification,
    )


def write_failure(row: RunJob, fields: FailureFields) -> None:
    """Store ``fields`` on ``row``."""
    row.traceback = fields.traceback
    row.error_message = fields.error_message
    if fields.classification is not None:
        row.cause = fields.classification.cause
        row.cause_class = fields.classification.cause_class
