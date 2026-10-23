"""Sync the configured backends (the backends file and the local sentinel)
into `ComputeBackendRow`s.
"""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import BackendType, ComputeBackendRow
from pypsa_app.backend.services.runs.backends_file import (
    BackendSpec,
    LocalBackendSpec,
    load_backends_file,
)
from pypsa_app.backend.settings import settings

# Local mode's single backend row, built in-process by `compute_backend_for`.
LOCAL_BACKEND_NAME = "local"


def sync_backends(db: Session, specs: Sequence[BackendSpec]) -> list[ComputeBackendRow]:
    """Upsert ``specs`` into the DB by name. Commits, returns every row.

    A row whose name is absent from ``specs`` flips inactive instead of being
    deleted, so a run that still points at it keeps a display name. The return
    includes inactive rows.
    """
    remaining = {spec.name: spec for spec in specs}
    for backend in db.scalars(select(ComputeBackendRow)).all():
        spec = remaining.pop(backend.name, None)
        if spec is None:
            backend.is_active = False
            continue
        backend.type = BackendType(spec.type)
        backend.is_active = True
        backend.is_default = getattr(spec, "default", False)

    for spec in remaining.values():
        db.add(
            ComputeBackendRow(
                name=spec.name,
                type=BackendType(spec.type),
                is_active=True,
                is_default=getattr(spec, "default", False),
            )
        )

    db.commit()
    return list(db.scalars(select(ComputeBackendRow)).all())


def load_configured_backends(db: Session) -> list[ComputeBackendRow]:
    """Sync the configured backends into the DB and return every row.

    Shared by boot, the worker and the chat registration. Loads no instances:
    `compute_backend_for` builds one per call from the row.
    """
    if settings.backends_file and not settings.backends_file_path.exists():
        msg = f"BACKENDS_FILE={settings.backends_file} does not exist"
        raise UnavailableError(msg)
    specs: list[BackendSpec] = list(load_backends_file(settings.backends_file_path))
    if settings.resolved_exec_runtime != "disabled":
        specs.insert(0, LocalBackendSpec())
    return sync_backends(db, specs)


def is_local_backend(backend: ComputeBackendRow | None) -> bool:
    """True when ``backend`` is the local sentinel backend, never for a None backend
    (its row was deleted, SET NULL).
    """
    return backend is not None and backend.type == BackendType.LOCAL


__all__ = [
    "LOCAL_BACKEND_NAME",
    "is_local_backend",
    "load_configured_backends",
    "sync_backends",
]
