"""Process setup: logging and error tracking, once per process."""

from typing import TYPE_CHECKING

from pypsa_app.backend.observability.logging import configure_logging
from pypsa_app.backend.observability.tracking import init_error_tracking

if TYPE_CHECKING:
    from pypsa_app.backend.observability.tracking import Settings


def bootstrap(settings: "Settings") -> None:
    """Set up logging and Sentry for this process.

    Idempotent, so any process (API, worker, CLI, flow subprocess) can call it.
    """
    configure_logging(settings.resolved_log_format)
    init_error_tracking(settings)
