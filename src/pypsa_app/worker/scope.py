"""The scope every job entry point runs inside."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from pypsa_app.backend.observability.bootstrap import bootstrap
from pypsa_app.backend.observability.correlation import bound
from pypsa_app.backend.settings import settings


@contextmanager
def job_scope(
    *,
    run_id: uuid.UUID | str | None = None,
    task_id: uuid.UUID | str | None = None,
) -> Iterator[None]:
    """Bind the correlation ids and bootstrap the process for one job, each job running
    in a fresh subprocess.
    """
    with bound(run_id=run_id, task_id=task_id):
        bootstrap(settings)
        yield
