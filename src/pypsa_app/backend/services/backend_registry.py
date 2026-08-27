"""Registry mapping backend IDs to SnakedispatchClient instances."""

import logging
import uuid
from typing import NamedTuple

from pypsa_app.backend.models import SnakedispatchBackend
from pypsa_app.backend.services.snakedispatch import (
    SnakedispatchClient,
    SnakedispatchError,
)
from pypsa_app.backend.services.snakedispatch_inprocess import (
    LOCAL_BACKEND_URL,
    InProcessSnakedispatchClient,
)

logger = logging.getLogger(__name__)


def _make_client(url: str) -> SnakedispatchClient:
    """The in-process client for the local backend, an HTTP client otherwise."""
    if url == LOCAL_BACKEND_URL:
        return InProcessSnakedispatchClient(url)
    return SnakedispatchClient(url)


class _BackendEntry(NamedTuple):
    name: str
    client: SnakedispatchClient


class BackendRegistry:
    """Maps backend_id → SnakedispatchClient.

    Filled by the API's lifespan, so it is populated in the uvicorn process and
    empty everywhere else. A Celery worker never runs that lifespan and must use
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
        """Return all registered clients."""
        return {bid: e.client for bid, e in self._backends.items()}

    def get_name(self, backend_id: uuid.UUID) -> str | None:
        """Return the display name for a backend."""
        entry = self._backends.get(backend_id)
        return entry.name if entry else None

    def clear(self) -> None:
        """Remove all registrations."""
        self._backends = {}


# Module-level singleton
backend_registry = BackendRegistry()


def client_for_backend(backend: SnakedispatchBackend) -> SnakedispatchClient:
    """A client built straight from a backend row.

    For the Celery worker, which has no registry to ask. Named rather than left
    as a bare constructor call so the second resolution path is findable from
    the first.
    """
    return _make_client(backend.url)
