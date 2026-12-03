"""The worker's and the run job's clocks and intervals as one value.

Tests hand a fake instead of patching module constants.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


@dataclass(frozen=True)
class Timing:
    """Clock, sleep and every interval of the worker loop and the run job (seconds)."""

    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    heartbeat_interval: float = 10.0
    # In-loop tasks renew faster, so a cancel reaches a turn within seconds.
    inloop_heartbeat_interval: float = 2.0
    # With ``kill_after`` and ``background_grace`` the stop stays under the supervisor's
    # 25 s sigint timeout and the compose 30 s stop_grace_period.
    stop_grace: float = 12.0
    kill_after: float = 5.0
    # With ``task_cancel_wait`` and ``background_grace`` the stop stays under 25 s.
    turn_stop_grace: float = 16.0
    # A cancelled task's INTERRUPTED write is shielded for this long.
    task_cancel_wait: float = 3.0
    background_grace: float = 4.0
    # A child whose job finished gets this long to exit while it sends its callback.
    done_grace: float = 30.0
    monitor_interval: float = 2.0
    # A poll per tick would write a ledger row a tick.
    usage_interval: float = 30.0
    # Slurm memoises `sacct` for 120 s, so polling faster only repeats its answer.
    slurm_usage_interval: float = 120.0
    launch_retry_seconds: float = 5.0
    busy_poll_seconds: float = 10.0
    settled_exit_timeout: float = 5.0


REAL = Timing()
