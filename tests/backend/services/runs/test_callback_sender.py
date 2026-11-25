"""The callback sender holder: installed recorders and the HTTP default."""

import logging
import uuid

import httpx
import pytest
import respx

from pypsa_app.backend import process_state
from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.services.runs import callback
from pypsa_app.backend.services.runs.callback import (
    HttpCallbackSender,
    pending_callback,
)
from tests.support.callbacks import record_callbacks

SECRET_URL = "https://hookuser:hookpass@hooks.example.com/tok-s3cr3t?key=qv4lue"


def test_module_functions_delegate_to_the_installed_sender() -> None:
    sender = record_callbacks()
    pending = pending_callback(uuid.uuid4(), RunStatus.COMPLETED, "http://x.invalid/h")
    assert pending is not None

    callback.send_pending(pending)
    callback.send_pending(None)

    assert sender.sent == [pending]


async def test_send_async_delegates_to_the_installed_sender() -> None:
    sender = record_callbacks()
    pending = pending_callback(uuid.uuid4(), RunStatus.FAILED, "http://x.invalid/h")
    assert pending is not None

    await callback.send_async(pending)

    assert sender.awaited == [pending]


def test_reset_restores_the_http_sender() -> None:
    record_callbacks()
    process_state.reset()
    assert isinstance(callback.sender.current(), HttpCallbackSender)


def _warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == logging.WARNING]


def _assert_secret_absent(log: str) -> None:
    assert "hooks.example.com" in log
    for secret in ("tok-s3cr3t", "qv4lue", "hookuser", "hookpass"):
        assert secret not in log


@respx.mock
def test_send_pending_logs_a_failed_delivery(caplog: pytest.LogCaptureFixture) -> None:
    respx.route().mock(side_effect=httpx.ConnectError("connection refused"))
    run_id = uuid.uuid4()
    pending = pending_callback(run_id, RunStatus.FAILED, SECRET_URL)

    with caplog.at_level(logging.WARNING, logger=callback.__name__):
        HttpCallbackSender().send_pending(pending)

    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert str(run_id) in warnings[0].getMessage()
    _assert_secret_absent(caplog.text)


@respx.mock
async def test_send_async_logs_a_failed_delivery(
    caplog: pytest.LogCaptureFixture,
) -> None:
    respx.route().mock(side_effect=httpx.ConnectError("connection refused"))
    run_id = uuid.uuid4()
    pending = pending_callback(run_id, RunStatus.FAILED, SECRET_URL)
    assert pending is not None

    with caplog.at_level(logging.WARNING, logger=callback.__name__):
        await HttpCallbackSender().send_async(pending)

    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert str(run_id) in warnings[0].getMessage()
    _assert_secret_absent(caplog.text)
