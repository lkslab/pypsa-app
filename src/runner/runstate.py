"""A run's state from the facts probed in its control directory.

`decide_state` answers either a `Verdict` or the name of the next fact it
needs, so the caller probes lazily and the probe order lives only here:
the exit file, then the cancelled marker, then the heartbeat age, then
liveness. Nothing in this module touches a transport.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from runner.models import JobState

# A heartbeat older than this means the wrapper is gone.
HEARTBEAT_STALE = 60.0
REASON_NEVER_STARTED = "controller never started"
REASON_UNREADABLE_EXIT = "unreadable exit file"


class Unprobed(enum.Enum):
    UNPROBED = "unprobed"


UNPROBED = Unprobed.UNPROBED

Need = Literal["exit", "cancelled", "heartbeat", "alive"]


@dataclass(frozen=True)
class Facts:
    """What the probes have found so far; `UNPROBED` until gathered.

    `exit_text` and `heartbeat_age` are None when their file is missing.
    """

    exit_text: str | Unprobed | None = UNPROBED
    cancelled: bool | Unprobed = UNPROBED
    heartbeat_age: float | Unprobed | None = UNPROBED
    alive: bool | Unprobed = UNPROBED


@dataclass(frozen=True)
class Verdict:
    state: JobState
    exit_code: int | None = None
    never_started: bool = False
    unreadable_exit: bool = False


def parse_exit_code(text: str) -> int | None:
    """The exit code in `text`, or None when it is not an integer."""
    try:
        return int(text.strip())
    except ValueError:
        return None


def decide_state(facts: Facts) -> Verdict | Need:  # noqa: PLR0911 one return per rule
    """The run's verdict, or the next fact needed to reach one."""
    if facts.exit_text is UNPROBED:
        return "exit"
    if facts.exit_text is not None and facts.exit_text.strip():
        # A non-empty exit file means the wrapper finished, even if its
        # content is lost.
        code = parse_exit_code(facts.exit_text)
        return Verdict("exited", exit_code=code, unreadable_exit=code is None)
    if facts.cancelled is UNPROBED:
        return "cancelled"
    if facts.cancelled:
        return Verdict("exited")
    if facts.heartbeat_age is UNPROBED:
        return "heartbeat"
    if facts.heartbeat_age is not None and facts.heartbeat_age < HEARTBEAT_STALE:
        return Verdict("running")
    if facts.alive is UNPROBED:
        return "alive"
    if facts.alive:
        return Verdict("queued")
    return Verdict("exited", never_started=facts.heartbeat_age is None)


def resolve_reason(verdict: Verdict, reason_text: str | None) -> str | None:
    """The reason an exited run reports, None for a live one."""
    if verdict.state != "exited":
        return None
    if verdict.never_started:
        return REASON_NEVER_STARTED
    reason = (reason_text or "").strip() or None
    if reason is None and verdict.unreadable_exit:
        return REASON_UNREADABLE_EXIT
    return reason
