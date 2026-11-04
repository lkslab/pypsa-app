"""The scripted fake model (`tests/helpers/fakellm.py`) as a real server on a free
port, and the assistant connection that points a turn at it."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from http.server import ThreadingHTTPServer
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.services import runtime_settings
from tests.helpers.agent_llm import seed_agent_models
from tests.helpers.fakellm import MODEL_ID, _Handler

if TYPE_CHECKING:
    from collections.abc import Iterator


@dataclass
class FakeEndpoint:
    """The provider endpoint a test scripts in place while the server runs.

    `calls` records the `n` models fetches, the `probes` model ids (requests with
    `max_tokens == 1`) and the `auth` headers of both.
    """

    url: str
    models: list[dict] = field(default_factory=lambda: [{"id": MODEL_ID}])
    models_status: int = 200
    models_error: str = ""
    probes: dict[str, str] = field(default_factory=dict)
    probe_status: int = 400
    calls: dict = field(default_factory=lambda: {"n": 0, "probes": [], "auth": []})

    @property
    def other_url(self) -> str:
        """The same server under another host name, a changed base URL."""
        return self.url.replace("127.0.0.1", "localhost")


@pytest.fixture
def fakellm_endpoint() -> Iterator[FakeEndpoint]:
    """A fakellm server on a free port and its scriptable endpoint."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    endpoint = FakeEndpoint(url=f"http://127.0.0.1:{server.server_port}/v1")
    server.endpoint = endpoint  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield endpoint
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def fakellm_server(fakellm_endpoint: FakeEndpoint) -> str:
    """The base URL (`.../v1`) of a fakellm server, torn down after the test."""
    return fakellm_endpoint.url


def make_fakellm_ready(base_url: str) -> None:
    """Store a connection to ``base_url`` and `MODEL_ID` as the one allowed model."""
    with new_session() as db:
        runtime_settings.set_value(db, runtime_settings.KEY_BASE_URL, base_url)
        runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
        seed_agent_models(db, MODEL_ID)
