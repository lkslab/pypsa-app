"""The extra={...} context reaches the log.

Roughly two dozen call sites pass context that way. The configured format
string named none of those keys, so the stdlib built the records and dropped
everything but the message.
"""

import json
import logging
import sys

import pytest

from pypsa_app.backend.observability.bootstrap import bootstrap
from pypsa_app.backend.observability.correlation import request_id_var
from pypsa_app.backend.observability.logging import (
    ContextFilter,
    JsonFormatter,
    configure_logging,
)
from pypsa_app.backend.settings import Settings
from tests.support.settings import BUCKET_SETTINGS

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"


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


def test_bootstrap_twice_leaves_one_root_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # conftest stubs this out, the test wants the real one.
    monkeypatch.setattr(
        "pypsa_app.backend.observability.bootstrap.configure_logging",
        configure_logging,
    )
    bootstrap(Settings())
    bootstrap(Settings())

    assert len(logging.getLogger().handlers) == 1


def test_bootstrap_reinitialises_sentry_with_the_dsn_on_each_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr("sentry_sdk.init", lambda **kwargs: calls.append(kwargs))
    settings = Settings(
        mode="server",
        **BUCKET_SETTINGS,
        database_url=POSTGRES_URL,
        redis_url=REDIS_URL,
        sentry_dsn="https://key@example.com/1",
    )

    bootstrap(settings)
    bootstrap(settings)

    assert [call["dsn"] for call in calls] == ["https://key@example.com/1"] * 2


def test_json_formatter_emits_one_parseable_object_with_the_fixed_keys() -> None:
    formatter = JsonFormatter()
    record = logging.LogRecord(
        "t", logging.INFO, __file__, 1, "Cached data", None, None
    )
    record.cache_key = "plot:abc"

    parsed = json.loads(formatter.format(record))

    assert parsed["msg"] == "Cached data"
    assert parsed["level"] == "INFO"
    assert parsed["logger"] == "t"
    assert parsed["cache_key"] == "plot:abc"
    assert "ts" in parsed


def test_json_formatter_includes_exc_when_the_record_carries_exception_info() -> None:
    formatter = JsonFormatter()
    try:
        raise ValueError("boom")
    except ValueError:
        record = logging.LogRecord(
            "t", logging.ERROR, __file__, 1, "Failed", None, sys.exc_info()
        )

    parsed = json.loads(formatter.format(record))

    assert "boom" in parsed["exc"]


def test_context_filter_adds_request_id_and_leaves_explicit_extra_untouched() -> None:
    filt = ContextFilter()
    token = request_id_var.set("req-123")
    try:
        record = logging.LogRecord(
            "t", logging.INFO, __file__, 1, "Started", None, None
        )
        record.run_id = "explicit-run"

        filt.filter(record)

        assert record.request_id == "req-123"
        assert record.run_id == "explicit-run"
    finally:
        request_id_var.reset(token)


def test_resolved_log_format_defaults_by_mode_and_can_be_overridden() -> None:
    assert Settings().resolved_log_format == "text"
    assert (
        Settings(
            mode="server",
            **BUCKET_SETTINGS,
            database_url=POSTGRES_URL,
            redis_url=REDIS_URL,
        ).resolved_log_format
        == "json"
    )
    assert (
        Settings(
            mode="server",
            **BUCKET_SETTINGS,
            database_url=POSTGRES_URL,
            redis_url=REDIS_URL,
            log_format="text",
        ).resolved_log_format
        == "text"
    )
