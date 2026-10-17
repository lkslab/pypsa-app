"""Sentry init, opt-in and off unless a DSN is configured.

`sentry_sdk` is imported lazily, inside the DSN branch, so a deployment that
never sets ``SENTRY_DSN`` never needs the dependency installed and never
pays the import.
"""

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.__version__ import __version__
from pypsa_app.backend.observability.correlation import request_id_var
from pypsa_app.backend.settings import Settings, settings

if TYPE_CHECKING:
    from sentry_sdk._types import Event


def _before_send(event: "Event", _hint: dict[str, Any]) -> "Event":
    request_id = request_id_var.get()
    if request_id is not None:
        event.setdefault("tags", {})["request_id"] = request_id
    return event


def init_error_tracking(settings: Settings) -> bool:
    """Initialise Sentry when a DSN is configured. Returns whether it was."""
    if not settings.sentry_dsn:
        return False

    try:
        import sentry_sdk  # noqa: PLC0415 (only imported when a DSN is configured)
        from sentry_sdk.integrations.fastapi import (  # noqa: PLC0415
            FastApiIntegration,
        )
        from sentry_sdk.integrations.starlette import (  # noqa: PLC0415
            StarletteIntegration,
        )
    except ImportError as exc:
        msg = (
            "SENTRY_DSN is set but sentry-sdk is not installed; "
            "install the server extra"
        )
        raise RuntimeError(msg) from exc

    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.sentry_environment,
        release=__version__,
        send_default_pii=False,
        traces_sample_rate=0.0,
        integrations=[FastApiIntegration(), StarletteIntegration()],
        before_send=_before_send,
    )
    return True


def capture_exception(exc: BaseException) -> None:
    """Report ``exc`` to Sentry when a DSN is configured, else do nothing."""
    if not settings.sentry_dsn:
        return
    import sentry_sdk  # noqa: PLC0415 (only imported when a DSN is configured)

    sentry_sdk.capture_exception(exc)
