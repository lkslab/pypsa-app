"""The scripted fake model (`tests/helpers/fakellm.py`) as a real server on a free
port, and the assistant connection that points a turn at it."""

from __future__ import annotations

import threading
from http.server import ThreadingHTTPServer
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent import llm
from tests.helpers.agent_llm import seed_agent_models, stub_models_fetch
from tests.helpers.fakellm import MODEL_ID, _Handler

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def fakellm_server() -> Iterator[str]:
    """The base URL (`.../v1`) of a fakellm server, torn down after the test."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def make_fakellm_ready(monkeypatch: pytest.MonkeyPatch, base_url: str) -> None:
    """Store a connection to ``base_url`` and `MODEL_ID` as the one allowed model."""
    llm._discovery_cache.clear()
    with new_session() as db:
        runtime_settings.set_value(db, runtime_settings.KEY_BASE_URL, base_url)
        runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
        stub_models_fetch(monkeypatch, {"data": [{"id": MODEL_ID}]})
        seed_agent_models(db, MODEL_ID)
