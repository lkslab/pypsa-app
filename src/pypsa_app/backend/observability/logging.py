"""Log formatting for the `extra={...}` context, in text or one-JSON-line form.

Half the app logs context through `extra`, which the stdlib renders only if
the format string names each key. Neither formatter here needs to, both walk
whatever `extra=` added to the record. `ContextFilter` extends that context
with the correlation ids `observability.correlation` binds, without
clobbering a call site's own explicit `extra={"run_id": ...}`.
"""

import json
import logging
from datetime import UTC, datetime
from typing import Any, Literal

from pypsa_app.backend.observability.correlation import current_context

LogFormat = Literal["text", "json"]

# Everything logging itself puts on a record; the rest came from extra=.
_RESERVED_LOG_KEYS = frozenset(
    logging.LogRecord("", 0, "", 0, "", None, None).__dict__
) | {"message", "asctime", "taskName"}


def _extra(record: logging.LogRecord) -> dict[str, Any]:
    return {
        key: value
        for key, value in record.__dict__.items()
        if key not in _RESERVED_LOG_KEYS
    }


class ContextFilter(logging.Filter):
    """Adds the bound correlation ids to a record, without overwriting extra=."""

    def filter(self, record: logging.LogRecord) -> bool:
        for key, value in current_context().items():
            if not hasattr(record, key):
                setattr(record, key, value)
        return True


class TextFormatter(logging.Formatter):
    """Append the extra={...} context to the message.

    Anything not part of a LogRecord's own fields is ours.
    """

    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        context = _extra(record)
        if not context:
            return base
        rendered = " ".join(f"{k}={v!r}" for k, v in sorted(context.items()))
        return f"{base} [{rendered}]"


class JsonFormatter(logging.Formatter):
    """One JSON object per line, fixed keys followed by the extra={...} context."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            **_extra(record),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=repr)


def configure_logging(fmt: LogFormat = "text", level: int = logging.INFO) -> None:
    """Install the root handler. Idempotent, so a second call is harmless."""
    formatter: logging.Formatter = (
        JsonFormatter()
        if fmt == "json"
        else TextFormatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    )
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    handler.addFilter(ContextFilter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
    # httpx logs every request at INFO; the Prefect runner polls constantly.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
