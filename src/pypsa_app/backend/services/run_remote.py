"""HPC-side live surfaces for a run, remote cancel and console streaming.

The counterpart to ``services/run_live.py`` for a run executing through
Snakedispatch rather than in-process Prefect. The workdir always comes from
``project_workdir.project_dir(run.project)``, never from an id, and every
Snakedispatch call is best-effort, since the caller (a route) must still
succeed regardless of the remote backend's health.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from pypsa_app.backend.services.backend_registry import is_local_backend
from pypsa_app.backend.services.compute import ComputeError
from pypsa_app.backend.services.project_workdir import project_dir
from pypsa_app.backend.services.run_live import sse_frame

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pypsa_app.backend.models import Run
    from pypsa_app.backend.services.backend_registry import BackendRegistry
    from pypsa_app.backend.services.compute import ComputeBackend

logger = logging.getLogger(__name__)

# Poll interval for _iter_console_lines while a job is still running, mirroring
# the retired SnakedispatchClient.iter_console_lines helper it replaces.
_POLL_INTERVAL = 0.5


def cancel_remote_job(run: Run, registry: BackendRegistry) -> None:
    """Best-effort cancel of an HPC run's remote Snakedispatch job.

    A no-op for a local run (nothing remote to cancel), before the wrapper
    flow ever submitted a job (``run.git_sha`` unset — the launcher reports
    it as soon as a job exists, well before it starts running), or once the
    run's project is gone (nothing left to compute the workdir from). Any
    compute backend error is logged, not raised. The route's own Prefect
    cancel is what actually settles the row, this is a courtesy on top.
    """
    if is_local_backend(run.backend) or run.git_sha is None or run.project is None:
        return
    backend = registry.require_backend(run.backend_id)
    try:
        backend.cancel(str(run.id), str(project_dir(run.project)))
    except ComputeError:
        logger.warning("Snakedispatch cancel failed for run %s", run.id, exc_info=True)


def _iter_console_lines(
    backend: ComputeBackend, job_id: str, workdir: str
) -> Iterator[str]:
    """Yield a job's console output line by line, following it live.

    Loops ``tail("console", offset)``, yielding each line of ``data``
    (newline stripped) and advancing ``offset`` to ``next_offset``. Stops
    once a chunk comes back both empty and ``exited``. An empty,
    not-yet-exited chunk sleeps ``_POLL_INTERVAL`` before polling again.
    """
    offset = 0
    while True:
        chunk = backend.tail(job_id, workdir, "console", offset)
        offset = chunk.next_offset
        if chunk.data:
            yield from chunk.data.splitlines()
        elif chunk.exited:
            return
        else:
            time.sleep(_POLL_INTERVAL)


def console_sse(run: Run, client: ComputeBackend) -> Iterator[bytes]:
    """SSE-framed console stream for an HPC run's remote job.

    Framed the same way ``run_live.prefect_log_sse`` frames a local run's
    Prefect log lines, one ``sse_frame`` per console line, a trailing
    ``event: done`` once ``_iter_console_lines`` stops (the job exited).
    Callers only reach this once ``run.project`` is already known non-None.
    """
    assert run.project is not None  # noqa: S101
    job_id = str(run.id)
    workdir = str(project_dir(run.project))
    for line in _iter_console_lines(client, job_id, workdir):
        yield sse_frame(line)
    yield b"event: done\ndata: \n\n"


def console_text(run: Run, client: ComputeBackend) -> Iterator[bytes]:
    """Plain-text console stream for an HPC run's remote job, sent as it lands.

    Same non-None-project precondition as ``console_sse``.
    """
    assert run.project is not None  # noqa: S101
    job_id = str(run.id)
    workdir = str(project_dir(run.project))
    for line in _iter_console_lines(client, job_id, workdir):
        yield f"{line}\n".encode()


__all__ = ["cancel_remote_job", "console_sse", "console_text"]
