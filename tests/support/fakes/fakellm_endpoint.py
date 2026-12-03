"""The scriptable endpoint behind a fakellm server, and the assistant connection
that points a turn at one."""

from __future__ import annotations

from dataclasses import dataclass, field

from pypsa_app.backend.database import new_session
from pypsa_app.backend.services import runtime_settings
from tests.support.agent_llm import seed_agent_models
from tests.support.fakes.fakellm import MODEL_ID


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


def make_fakellm_ready(base_url: str) -> None:
    """Store a connection to ``base_url`` and `MODEL_ID` as the one allowed model."""
    with new_session() as db:
        runtime_settings.write(db, {"agent_llm_base_url": base_url}, actor="test")
        runtime_settings.write(db, {"agent_llm_api_key": "sk-test"}, actor="test")
        seed_agent_models(db, MODEL_ID)
