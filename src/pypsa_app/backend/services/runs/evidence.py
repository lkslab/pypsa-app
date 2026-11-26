"""Renders and recognises a failed job's stored evidence (`RunJob.traceback`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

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
