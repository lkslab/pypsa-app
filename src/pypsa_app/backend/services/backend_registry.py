"""Registry mapping backend IDs to `ComputeBackend` instances, and the
startup DB sync that feeds it.
"""

import logging
import uuid
from collections.abc import Iterable, Mapping
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import SnakedispatchBackend
from pypsa_app.backend.services.compute import (
    ComputeBackend,
    ComputeError,
    compute_backend_for,
)

logger = logging.getLogger(__name__)

# Local mode's single backend row. The sentinel URL never resolves to a real
# HTTP backend: local runs execute through the same run flow (tasks/run_flow.py)
# as every other backend, over the in-process LocalComputeBackend that
# compute_backend_for builds for this URL.
LOCAL_BACKEND_NAME = "local"
LOCAL_BACKEND_URL = "prefect-local://runs"


class _BackendEntry(NamedTuple):
    name: str
    backend: ComputeBackend


class BackendRegistry:
    """Maps backend_id → ComputeBackend.

    Filled by the API's lifespan, so it is populated in the uvicorn process and
    empty everywhere else. A task worker never runs that lifespan and must build
    a backend straight from a row it loaded itself (`compute_backend_for`);
    asking the registry there returns None for every id.

    Uses a single dict so every mutation is a single pointer swap
    (atomic under CPython's GIL).
    """

    def __init__(self) -> None:
        self._backends: dict[uuid.UUID, _BackendEntry] = {}

    def register(self, backend_id: uuid.UUID, name: str, url: str) -> None:
        """Register or update a backend."""
        row = SnakedispatchBackend(id=backend_id, name=name, url=url)
        self._backends[backend_id] = _BackendEntry(name, compute_backend_for(row))
        logger.info("Registered backend %s (%s) → %s", name, backend_id, url)

    def get_backend(self, backend_id: uuid.UUID | None) -> ComputeBackend | None:
        """The backend for a backend_id, or None. For best-effort paths only.

        Accepts None because Run.backend_id is nullable — the backend row is
        SET NULL on delete, and a run outlives the backend that ran it.
        """
        if backend_id is None:
            return None
        entry = self._backends.get(backend_id)
        return entry.backend if entry else None

    def require_backend(self, backend_id: uuid.UUID | None) -> ComputeBackend:
        """The backend for a backend_id, or 503. For paths that need it to proceed.

        Raises ComputeError rather than HTTPException so this stays out of
        the API layer; main.py already turns it into a response.
        """
        backend = self.get_backend(backend_id)
        if backend is None:
            msg = "Run backend is not available"
            raise ComputeError(503, msg)
        return backend

    def all_backends(self) -> dict[uuid.UUID, ComputeBackend]:
        """Every registered backend."""
        return {bid: e.backend for bid, e in self._backends.items()}

    def get_name(self, backend_id: uuid.UUID) -> str | None:
        """Return the display name for a backend."""
        entry = self._backends.get(backend_id)
        return entry.name if entry else None

    def clear(self) -> None:
        """Remove all registrations."""
        self._backends = {}

    def load(self, rows: Iterable[SnakedispatchBackend]) -> None:
        """Replace every registration with the active rows in ``rows``.

        Called by the lifespan after ``sync_backends``/``sync_local_backend``
        has committed, so ids are always real DB ids. An inactive row is
        dropped silently rather than registered and immediately unreachable.
        """
        self.clear()
        for row in rows:
            if row.is_active:
                self.register(row.id, row.name, row.url)


def sync_backends(
    db: Session, configured: Mapping[str, str]
) -> list[SnakedispatchBackend]:
    """Upsert ``configured`` (name -> url) into the DB. Commits, returns every row.

    A configured name updates its url and flips ``is_active`` on; a name no
    longer configured flips off rather than being deleted, so a run that still
    points at it keeps a display name; anything left in ``configured`` after
    matching existing rows is a brand new backend, inserted active. Includes
    both active and inactive rows in the return, so a caller wanting only the
    live set filters on ``is_active`` itself (``BackendRegistry.load`` does).
    """
    remaining = dict(configured)
    for backend in db.scalars(select(SnakedispatchBackend)).all():
        if backend.name in remaining:
            backend.url = remaining.pop(backend.name)
            backend.is_active = True
        else:
            backend.is_active = False

    for name, url in remaining.items():
        db.add(SnakedispatchBackend(name=name, url=url, is_active=True))

    db.commit()
    return list(db.scalars(select(SnakedispatchBackend)).all())


def sync_local_backend(db: Session) -> SnakedispatchBackend:
    """Upsert the single local sentinel row, deactivating every other row.

    Local runs execute as a Prefect flow, not through a compute backend
    resolved from the registry, so the row this seeds is registered with a
    LocalComputeBackend once loaded (see ``compute_backend_for``).
    """
    local_row = None
    for backend in db.scalars(select(SnakedispatchBackend)).all():
        if backend.name == LOCAL_BACKEND_NAME:
            backend.url = LOCAL_BACKEND_URL
            backend.is_active = True
            local_row = backend
        else:
            backend.is_active = False

    if local_row is None:
        local_row = SnakedispatchBackend(
            name=LOCAL_BACKEND_NAME, url=LOCAL_BACKEND_URL, is_active=True
        )
        db.add(local_row)

    db.commit()
    return local_row


def probe_backends(registry: BackendRegistry) -> None:
    """Non-fatal startup health check over every backend the registry holds.

    ``health()`` never raises by contract — each adapter reports an
    unreachable backend as a ``None`` return, not an exception — so this
    only branches on that: WARNING when unreachable, WARNING naming a
    degraded (non-``"ok"``) launcher status, INFO with the reported
    ``runtime`` otherwise, plus an extra WARNING when a backend reports
    ``runtime == "microvm"`` with no ``image_digest`` (a launcher that
    should be able to verify its image but hasn't). Either way the app still
    starts; an unreachable or misreporting backend at startup does not stop
    it from serving.
    """
    for backend_id, backend in registry.all_backends().items():
        name = registry.get_name(backend_id)
        health = backend.health()
        if health is None:
            logger.warning("Compute backend %s unreachable at startup", name)
            continue
        if health.status != "ok":
            logger.warning(
                "Compute backend %s degraded at startup (status=%s, runtime=%s)",
                name,
                health.status,
                health.runtime,
            )
        else:
            logger.info(
                "Compute backend %s connected (runtime=%s)", name, health.runtime
            )
        if health.runtime == "microvm" and health.image_digest is None:
            logger.warning(
                "Compute backend %s reports runtime=microvm with no image_digest",
                name,
            )


def is_local_backend(backend: SnakedispatchBackend | None) -> bool:
    """True when ``backend`` is the local Prefect sentinel backend.

    Distinct from a null git_sha on a run: an HPC run has none set either,
    for the brief window between dispatch and the run flow's own ``launch``
    task actually landing (``tasks/run_flow.py``). ``backend`` is None when
    a run's backend row was since deleted (SET NULL), which has no way left
    to tell, so it resolves to False here — never local — and callers fall
    through to whichever check they already apply for that case.
    """
    return backend is not None and backend.url == LOCAL_BACKEND_URL


__all__ = [
    "LOCAL_BACKEND_NAME",
    "LOCAL_BACKEND_URL",
    "BackendRegistry",
    # Re-exported: the reconcile poller's adoption probe resolves backends
    # through this module attribute, so one test patch covers registry and probe.
    "compute_backend_for",
    "is_local_backend",
    "probe_backends",
    "sync_backends",
    "sync_local_backend",
]
