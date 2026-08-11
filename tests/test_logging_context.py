"""The extra={...} context reaches the log.

Roughly two dozen call sites pass context that way. The configured format
string named none of those keys, so the stdlib built the records and dropped
everything but the message.
"""

import logging

import pytest

from pypsa_app.backend.main import configure_logging


@pytest.fixture(autouse=True)
def _configured() -> None:
    configure_logging()


def test_extra_context_is_appended(caplog: pytest.LogCaptureFixture) -> None:
    formatter = logging.getLogger().handlers[0].formatter
    record = logging.LogRecord(
        "t", logging.INFO, __file__, 1, "Cached data", None, None
    )
    record.cache_key = "plot:abc"
    record.ttl = 60

    rendered = formatter.format(record)

    assert "Cached data" in rendered
    assert "cache_key='plot:abc'" in rendered
    assert "ttl=60" in rendered


def test_a_message_without_context_is_left_alone() -> None:
    formatter = logging.getLogger().handlers[0].formatter
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "Plain", None, None)

    assert formatter.format(record).endswith("Plain")


def test_logging_internals_are_not_mistaken_for_context() -> None:
    """A LogRecord carries a dozen of its own attributes; none should show up."""
    formatter = logging.getLogger().handlers[0].formatter
    record = logging.LogRecord(
        "t", logging.INFO, __file__, 1, "Hello %s", ("world",), None
    )

    rendered = formatter.format(record)

    assert rendered.endswith("Hello world")
    for internal in ("lineno", "pathname", "levelno", "args", "msg"):
        assert internal not in rendered


def test_configure_logging_can_be_called_twice() -> None:
    configure_logging()
    configure_logging()

    assert len(logging.getLogger().handlers) == 1
