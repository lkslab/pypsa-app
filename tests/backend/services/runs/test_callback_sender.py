"""The callback sender holder: installed recorders and the HTTP default."""

import uuid

from pypsa_app.backend import process_state
from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.services.runs import callback
from pypsa_app.backend.services.runs.callback import (
    HttpCallbackSender,
    pending_callback,
)
from tests.support.callbacks import record_callbacks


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
