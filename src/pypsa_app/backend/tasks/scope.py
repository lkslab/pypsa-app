"""The scope every flow entry point runs inside."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from pypsa_app.backend.observability.bootstrap import bootstrap
from pypsa_app.backend.observability.correlation import bound
from pypsa_app.backend.settings import settings


@contextmanager
def flow_scope(
    *,
    run_id: uuid.UUID | str | None = None,
    task_id: uuid.UUID | str | None = None,
) -> Iterator[None]:
    """Bind the correlation ids and bootstrap the process for one flow run.

    A fresh subprocess per flow run never ran bootstrap, so nothing app-side
    would otherwise be correlated, formatted or reported to Sentry.
    """
    with bound(run_id=run_id, task_id=task_id):
        bootstrap(settings)
        yield
