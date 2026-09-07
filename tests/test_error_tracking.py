"""init_error_tracking and the catch-all handler's guarded capture_exception."""

import builtins

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.observability.correlation import request_id_var
from pypsa_app.backend.observability.tracking import init_error_tracking
from pypsa_app.backend.settings import Settings

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"


def server_settings(**overrides: object) -> Settings:
    return Settings(
        mode="server", database_url=POSTGRES_URL, redis_url=REDIS_URL, **overrides
    )


def test_returns_false_and_never_imports_the_sdk_when_dsn_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_import = builtins.__import__

    def guard(name: str, *args: object, **kwargs: object) -> object:
        if name == "sentry_sdk" or name.startswith("sentry_sdk."):
            msg = "sentry_sdk must not be imported when SENTRY_DSN is unset"
            raise AssertionError(msg)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guard)

    assert init_error_tracking(Settings()) is False


def test_a_dsn_initialises_the_sdk_with_environment_release_and_pii_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: dict[str, object] = {}
    monkeypatch.setattr("sentry_sdk.init", lambda **kwargs: calls.update(kwargs))
    settings = server_settings(
        sentry_dsn="https://key@example.com/1", sentry_environment="staging"
    )

    assert init_error_tracking(settings) is True
    assert calls["dsn"] == "https://key@example.com/1"
    assert calls["environment"] == "staging"
    assert calls["send_default_pii"] is False
    assert calls["traces_sample_rate"] == 0.0
    assert "release" in calls


def test_before_send_tags_the_event_with_the_current_request_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: dict[str, object] = {}
    monkeypatch.setattr("sentry_sdk.init", lambda **kwargs: calls.update(kwargs))
    settings = server_settings(sentry_dsn="https://key@example.com/1")
    init_error_tracking(settings)

    before_send = calls["before_send"]
    token = request_id_var.set("req-abc")
    try:
        event = before_send({}, {})
    finally:
        request_id_var.reset(token)

    assert event["tags"]["request_id"] == "req-abc"


def test_sentry_dsn_under_mode_local_is_rejected_as_a_server_mode_setting() -> None:
    with pytest.raises(ValueError, match=r"SENTRY_DSN.*MODE=local"):
        Settings(sentry_dsn="https://key@example.com/1")


def test_capture_exception_once_for_unexpected_error_never_for_domain_error(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    monkeypatch.setattr("sentry_sdk.capture_exception", calls.append)

    router = APIRouter()

    @router.get("/oops")
    def _oops() -> None:
        msg = "boom"
        raise RuntimeError(msg)

    @router.get("/domain-oops")
    def _domain_oops() -> None:
        msg = "nope"
        raise DomainError(msg, status_code=418)

    app = app_factory((router, ""), sentry_dsn="https://key@example.com/1")
    client = TestClient(app, raise_server_exceptions=False)

    client.get("/oops")
    assert len(calls) == 1

    client.get("/domain-oops")
    assert len(calls) == 1
