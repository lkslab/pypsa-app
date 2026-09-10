"""HPC-side live surfaces for a run: remote cancel and console streaming.

The counterpart to ``services/run_live.py`` for a run executing through
Snakedispatch rather than in-process Prefect: the workdir always comes from
``project_workdir.project_dir(run.project)``, never from an id, and every
Snakedispatch call is best-effort where the caller (a route) must still
succeed regardless of the remote backend's health.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pypsa_app.backend.services.project_workdir import project_dir
from pypsa_app.backend.services.run_live import sse_frame
from pypsa_app.backend.services.snakedispatch import SnakedispatchError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pypsa_app.backend.models import Run
    from pypsa_app.backend.services.backend_registry import BackendRegistry
    from pypsa_app.backend.services.snakedispatch import SnakedispatchClient

logger = logging.getLogger(__name__)


def cancel_remote_job(run: Run, registry: BackendRegistry) -> None:
    """Best-effort cancel of an HPC run's remote Snakedispatch job.

    A no-op before the wrapper flow ever submitted one, or once the run's
    project is gone (nothing left to compute the workdir from). Any
    Snakedispatch error is logged, not raised: the route's own Prefect
    cancel is what actually settles the row, this is a courtesy on top.
    """
    if run.snakedispatch_job_id is None or run.project is None:
        return
    client = registry.require_client(run.backend_id)
    try:
        client.cancel_job(str(run.snakedispatch_job_id), str(project_dir(run.project)))
    except SnakedispatchError:
        logger.warning("Snakedispatch cancel failed for run %s", run.id, exc_info=True)


def console_sse(run: Run, client: SnakedispatchClient) -> Iterator[bytes]:
    """SSE-framed console stream for an HPC run's remote job.

    Framed the same way ``run_live.prefect_log_sse`` frames a local run's
    Prefect log lines: one ``sse_frame`` per console line, a trailing
    ``event: done`` once ``iter_console_lines`` stops (the job exited).
    Callers (``routes/runs.py``) only reach this once ``run.project`` is
    already known non-None.
    """
    assert run.project is not None  # noqa: S101
    job_id = str(run.snakedispatch_job_id)
    workdir = str(project_dir(run.project))
    for line in client.iter_console_lines(job_id, workdir):
        yield sse_frame(line)
    yield b"event: done\ndata: \n\n"


def console_text(run: Run, client: SnakedispatchClient) -> Iterator[bytes]:
    """Plain-text console stream for an HPC run's remote job, sent as it lands.

    Same non-None-project precondition as ``console_sse``.
    """
    assert run.project is not None  # noqa: S101
    job_id = str(run.snakedispatch_job_id)
    workdir = str(project_dir(run.project))
    for line in client.iter_console_lines(job_id, workdir):
        yield f"{line}\n".encode()


__all__ = ["cancel_remote_job", "console_sse", "console_text"]
