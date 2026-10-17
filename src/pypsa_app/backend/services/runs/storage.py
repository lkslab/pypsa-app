"""App-side per-run console log storage under ``settings.runs_path``.

The run job (``tasks/run_job.py``) is the only writer: it appends the compute
backend's console tail to a run's ``stdout.log`` as it monitors the job.
Everything else reads it, ``services/runs/logs.py``'s two tail generators and
the agent's failed-run resume context. The only module in the app allowed to
read ``settings.runs_path`` directly (``tests/test_layering.py`` pins it), so
a caller always goes through a run id, never a raw path.
"""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

_CONSOLE_LOG_NAME = "stdout.log"


def run_dir(run_id: uuid.UUID) -> Path:
    """The directory holding one run's app-side storage."""
    return settings.runs_path / str(run_id)


def console_log_path(run_id: uuid.UUID) -> Path:
    """The run's console log file, whether or not it exists yet."""
    return run_dir(run_id) / _CONSOLE_LOG_NAME


def append_console(run_id: uuid.UUID, text: str) -> int:
    """Append ``text`` to the run's console log, creating its directory on
    first write. Returns the file's new size in bytes."""
    path = console_log_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as f:
        f.write(text.encode())
        return f.tell()


def console_size(run_id: uuid.UUID) -> int:
    """The console log's current size in bytes, 0 when it does not exist yet."""
    path = console_log_path(run_id)
    if not path.is_file():
        return 0
    return path.stat().st_size


def read_console(run_id: uuid.UUID, offset: int, limit: int) -> bytes:
    """Up to ``limit`` bytes of the console log starting at ``offset``.

    Empty past the end of the file, or when the log does not exist yet —
    both are "nothing new" to a caller tailing by offset, not an error.
    """
    path = console_log_path(run_id)
    if not path.is_file():
        return b""
    with path.open("rb") as f:
        f.seek(offset)
        return f.read(limit)


def read_console_tail(run_id: uuid.UUID, max_bytes: int) -> str:
    """The last ``max_bytes`` of the console log, decoded leniently.

    Reading from an arbitrary byte offset near the end of the file can start
    mid-line; when it does, the leading partial line is dropped so the
    result never opens on a truncated fragment. A window that happens to
    cover the whole file (or a single line longer than the window) is
    returned as-is rather than losing content to a cut that was never
    needed. Empty when the log does not exist yet.
    """
    path = console_log_path(run_id)
    if not path.is_file():
        return ""
    size = path.stat().st_size
    start = max(0, size - max_bytes)
    with path.open("rb") as f:
        f.seek(start)
        data = f.read()
    text = data.decode("utf-8", errors="replace")
    if start == 0:
        return text
    before, newline, after = text.partition("\n")
    del before
    return after if newline else text


def delete_run_storage(run_id: uuid.UUID) -> None:
    """Remove a run's whole storage directory. A no-op when it is absent."""
    shutil.rmtree(run_dir(run_id), ignore_errors=True)


__all__ = [
    "append_console",
    "console_log_path",
    "console_size",
    "delete_run_storage",
    "read_console",
    "read_console_tail",
    "run_dir",
]
