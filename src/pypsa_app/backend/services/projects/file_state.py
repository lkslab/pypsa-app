"""Where one path stands at the door."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class FileState:
    """Where one path stands after `materialize`.

    `present` and `fetched` are readable on the hub now. `remote` and `too_large` carry
    the size left to transfer, `live` the run that blocks the door. `filling` is a
    background fill that has not reached the path yet, with its progress in bytes.
    """

    path: str
    state: Literal[
        "present", "fetched", "remote", "too_large", "missing", "live", "filling"
    ]
    size: int | None = None
    source: str | None = None
    run_id: str | None = None
    mismatch: bool = False
    bytes_done: int | None = None
    bytes_total: int | None = None
    fill_id: str | None = None
    # Set only by `peek`, for a `present` file.
    mtime_ns: int | None = None
