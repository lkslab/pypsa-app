"""Fixtures for the runtime settings route tests."""

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes import settings as settings_routes
from pypsa_app.backend.api.routes import version
from pypsa_app.backend.main import create_app
from tests.backend.api.routes.settings.helpers import API
from tests.support.fakes.fakellm_endpoint import FakeEndpoint
from tests.support.settings import settings_override
from tests.support.worker import IdleWorker


@pytest.fixture
def endpoint(fakellm_endpoint: FakeEndpoint) -> FakeEndpoint:
    """The provider endpoint a test scripts and points the connection at."""
    return fakellm_endpoint


@pytest.fixture
def local_app(tmp_path):
    """A local-mode app on a fresh SQLite database, migrations applied."""
    settings_override(mode="local", data_dir=str(tmp_path))
    with TestClient(create_app(worker_factory=IdleWorker)) as client:
        yield client


@pytest.fixture
def settings_overrides(endpoint: FakeEndpoint) -> dict[str, object]:
    """Server mode with AGENT_LLM_BASE_URL set in the environment (a keyless local
    endpoint), so a connection resolves with no saved override."""
    return {"mode": "server", "agent_llm_base_url": endpoint.url}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return (
        (settings_routes.router, f"{API}/settings"),
        (version.router, f"{API}/version"),
    )


@pytest.fixture
def env_app(app: FastAPI) -> TestClient:
    """The settings and version routers over the `settings_overrides` environment."""
    return TestClient(app)


@pytest.fixture(autouse=True)
def _isolate_discovery(endpoint: FakeEndpoint) -> None:
    """Default the endpoint to an empty listing, so no test reaches a real provider.

    A local-mode connection only moves off the default URL through a saved `base_url`.
    """
    endpoint.models = []
