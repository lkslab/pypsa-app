"""Process setup: logging and error tracking, once per process."""

from typing import TYPE_CHECKING

from pypsa_app.backend.observability.logging import configure_logging
from pypsa_app.backend.observability.tracking import init_error_tracking
from recordstats import set_cache_capacity

if TYPE_CHECKING:
    from pypsa_app.backend.settings import Settings


def bootstrap(settings: "Settings") -> None:
    """Set up logging, Sentry and the record cache for this process.

    Idempotent, so any process (API, worker, CLI, flow subprocess) can call it.
    """
    configure_logging(settings.resolved_log_format)
    init_error_tracking(settings)
    set_cache_capacity(settings.record_cache_size)
