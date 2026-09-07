"""Registry mapping backend IDs to SnakedispatchClient instances."""

import logging
import uuid
from typing import NamedTuple

from pypsa_app.backend.models import SnakedispatchBackend
from pypsa_app.backend.services.snakedispatch import (
    SnakedispatchClient,
    SnakedispatchError,
)

logger = logging.getLogger(__name__)

# Local mode's single backend row. The sentinel URL never resolves to a real
# client: local runs execute as a Prefect flow (tasks/run_flows.py), submitted
# straight from the flow-run id rather than through a SnakedispatchClient.
LOCAL_BACKEND_NAME = "local"
LOCAL_BACKEND_URL = "prefect-local://runs"


def _make_client(url: str) -> SnakedispatchClient | None:
    """A client for ``url``, or None for the local Prefect sentinel."""
    if url == LOCAL_BACKEND_URL:
        return None
    return SnakedispatchClient(url)


class _BackendEntry(NamedTuple):
    name: str
    client: SnakedispatchClient | None


class BackendRegistry:
    """Maps backend_id → SnakedispatchClient.

    Filled by the API's lifespan, so it is populated in the uvicorn process and
    empty everywhere else. A task worker never runs that lifespan and must use
    ``client_for_backend`` with a row it loaded itself; asking the registry there
    returns None for every id.

    Uses a single dict so every mutation is a single pointer swap
    (atomic under CPython's GIL).
    """

    def __init__(self) -> None:
        self._backends: dict[uuid.UUID, _BackendEntry] = {}

    def register(self, backend_id: uuid.UUID, name: str, url: str) -> None:
        """Register or update a backend client."""
        self._backends[backend_id] = _BackendEntry(name, _make_client(url))
        logger.info("Registered backend %s (%s) → %s", name, backend_id, url)

    def get_client(self, backend_id: uuid.UUID | None) -> SnakedispatchClient | None:
        """The client for a backend, or None. For best-effort paths only.

        Accepts None because Run.backend_id is nullable — the backend row is
        SET NULL on delete, and a run outlives the backend that ran it.
        """
        if backend_id is None:
            return None
        entry = self._backends.get(backend_id)
        return entry.client if entry else None

    def require_client(self, backend_id: uuid.UUID | None) -> SnakedispatchClient:
        """The client for a backend, or 503. For paths that cannot proceed without it.

        Raises SnakedispatchError rather than HTTPException so this stays out of
        the API layer; main.py already turns it into a response.
        """
        client = self.get_client(backend_id)
        if client is None:
            msg = "Run backend is not available"
            raise SnakedispatchError(503, msg)
        return client

    def all_clients(self) -> dict[uuid.UUID, SnakedispatchClient]:
        """Every registered backend that actually has a client.

        Excludes the local Prefect sentinel, which registers with no client:
        main.py's startup health check has nothing to ask a sentinel with no
        real endpoint, and skips it by never seeing it here.
        """
        return {
            bid: e.client for bid, e in self._backends.items() if e.client is not None
        }

    def get_name(self, backend_id: uuid.UUID) -> str | None:
        """Return the display name for a backend."""
        entry = self._backends.get(backend_id)
        return entry.name if entry else None

    def clear(self) -> None:
        """Remove all registrations."""
        self._backends = {}


# Module-level singleton
backend_registry = BackendRegistry()


def is_local_backend(backend: SnakedispatchBackend | None) -> bool:
    """True when ``backend`` is the local Prefect sentinel backend.

    Distinct from a null Snakedispatch job id on a run: an HPC run has no job
    id yet either, for the brief window between dispatch and its wrapper
    flow's submit call actually landing (``tasks/run_flows.py``'s
    ``_mark_submitted``). ``backend`` is None when a run's backend row was
    since deleted (SET NULL), which has no way left to tell, so it resolves
    to False here — never local — and callers fall through to whichever
    check they already apply for that case.
    """
    return backend is not None and backend.url == LOCAL_BACKEND_URL


def client_for_backend(backend: SnakedispatchBackend) -> SnakedispatchClient | None:
    """A client built straight from a backend row, or None for the local sentinel.

    For a task worker, which has no registry to ask. Named rather than left
    as a bare constructor call so the second resolution path is findable from
    the first.
    """
    return _make_client(backend.url)
