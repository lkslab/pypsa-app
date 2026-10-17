"""Registry mapping backend IDs to `ComputeBackend` instances, and the
startup DB sync that feeds it.
"""

import logging
import uuid
from collections.abc import Iterable, Sequence
from http import HTTPStatus
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import BackendType, ComputeBackendRow
from pypsa_app.backend.observability.health import Check, healthy, unconfined
from pypsa_app.backend.services.runs.backends_file import (
    BackendsFileError,
    BackendSpec,
    LocalBackendSpec,
    load_backends_file,
)
from pypsa_app.backend.services.runs.compute import (
    ComputeBackend,
    ComputeError,
    compute_backend_for,
)
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

# Local mode's single backend row. Its type resolves to the in-process
# LocalComputeBackend (compute_backend_for), never a real HTTP backend.
# Local runs execute through the same run flow (tasks/run_flow.py) as every
# other backend.
LOCAL_BACKEND_NAME = "local"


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

    def register(self, row: ComputeBackendRow) -> None:
        """Register or update a backend from a DB row.

        A row whose type has no adapter yet (`compute_backend_for` raises a
        501 `ComputeError`) is logged at WARNING and skipped rather than
        failing boot. The row still lists through the API, and
        `require_backend` answers 503 for it. Any other `ComputeError` (a
        slurm-ssh row not declared in the backends file, for instance) is a
        misconfiguration, not a missing adapter, and re-raises through to
        the caller.
        """
        entry = self._entry_for(row)
        if entry is not None:
            self._backends = {**self._backends, row.id: entry}

    @staticmethod
    def _entry_for(row: ComputeBackendRow) -> _BackendEntry | None:
        try:
            backend = compute_backend_for(row)
        except ComputeError as exc:
            if exc.status_code != HTTPStatus.NOT_IMPLEMENTED:
                raise
            logger.warning(
                "Backend %s (%s) not registered: %s", row.name, row.id, exc.detail
            )
            return None
        logger.info("Registered backend %s (%s)", row.name, row.id)
        return _BackendEntry(row.name, backend)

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

    def load(self, rows: Iterable[ComputeBackendRow]) -> None:
        """Replace every registration with the active rows in ``rows``.

        Called after ``sync_backends`` has committed, so ids are always real
        DB ids. An inactive row is dropped silently rather than registered
        and immediately unreachable. The new set is built aside and swapped
        in once, so a dispatch during a chat registration never sees an
        empty registry.
        """
        entries: dict[uuid.UUID, _BackendEntry] = {}
        for row in rows:
            if not row.is_active:
                continue
            entry = self._entry_for(row)
            if entry is not None:
                entries[row.id] = entry
        self._backends = entries


def sync_backends(db: Session, specs: Sequence[BackendSpec]) -> list[ComputeBackendRow]:
    """Upsert ``specs`` into the DB by name. Commits, returns every row.

    A spec whose name matches an existing row updates its type and flips
    ``is_active`` on. A row whose name is absent from ``specs`` flips off
    rather than being deleted, so a run that still points at it keeps a
    display name. A name with no matching row is a brand new backend,
    inserted active. Includes both active and inactive rows in the return,
    so a caller wanting only the live set filters on ``is_active`` itself
    (``BackendRegistry.load`` does).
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


def load_configured_backends(
    db: Session, registry: BackendRegistry
) -> list[ComputeBackendRow]:
    """Sync the configured backends into the DB and load the live ones into `registry`.

    Shared by boot and the chat registration, so a new entry goes live without
    a restart.
    """
    if settings.backends_file and not settings.backends_file_path.exists():
        msg = f"BACKENDS_FILE={settings.backends_file} does not exist"
        raise BackendsFileError(msg)
    specs: list[BackendSpec] = list(load_backends_file(settings.backends_file_path))
    if settings.resolved_run_runtime != "disabled":
        specs.insert(0, LocalBackendSpec())
    rows = sync_backends(db, specs)
    registry.load(rows)
    return rows


def is_local_backend(backend: ComputeBackendRow | None) -> bool:
    """True when ``backend`` is the local Prefect sentinel backend.

    Distinct from a null git_sha on a run: an HPC run has none set either,
    for the brief window between dispatch and the run flow's own ``launch``
    task actually landing (``tasks/run_flow.py``). ``backend`` is None when
    a run's backend row was since deleted (SET NULL), which has no way left
    to tell, so it resolves to False here — never local — and callers fall
    through to whichever check they already apply for that case.
    """
    return backend is not None and backend.type == BackendType.LOCAL


__all__ = [
    "LOCAL_BACKEND_NAME",
    "BackendRegistry",
    "RunsProbe",
    # Re-exported: the reconcile poller's adoption probe resolves backends
    # through this module attribute, so one test patch covers registry and probe.
    "compute_backend_for",
    "is_local_backend",
    "load_configured_backends",
    "sync_backends",
]


class RunsProbe:
    """The resolved run runtime, not a probe of anything remote. It is this
    process's own config, so `disabled` and `microvm` always report healthy
    since a lying config fails the real confined run tests instead.
    A server-mode `unsafe-process` mirrors the agent probe's `unconfined`
    convention (an honestly reported unsafe runtime, not a failure); local
    mode always resolves to `unsafe-process` too but stays plain healthy,
    since single-user local mode has no other runtime to choose. `detail`
    stays the resolved runtime verbatim either way, `checks["runs"]` is the
    integration suite's own signal for which shape the stack came up in.
    """

    name = "runs"

    async def check(self) -> Check:
        runtime = settings.resolved_run_runtime
        # The configured field is server-only, local mode's resolved one stays healthy.
        if settings.run_runtime == "unsafe-process":
            return unconfined(runtime)
        return healthy(runtime)
