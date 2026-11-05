"""Fixtures shared by the agent route tests."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.api.routes.version import router as version_router
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.backend.api.routes.agent.helpers import AGENT_PREFIX
from tests.helpers.agent_llm import seed_agent_models
from tests.helpers.compute import FakeComputeBackend, install_fake_backend


@pytest.fixture(autouse=True)
def _default_model(db: Session) -> None:
    """One curated `default-model` row keeps the assistant `ready`, a test needing
    another set replaces it."""
    seed_agent_models(db, "default-model")


@pytest.fixture(autouse=True)
def _stub_backend_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_add_backend` inserts a real row so dispatch and allowlist logic run for real.

    Every row resolves to a cheap stub, the adapter contract is tested elsewhere.
    """
    install_fake_backend(FakeComputeBackend())


@pytest.fixture
def app(app_factory) -> FastAPI:
    """The agent and version routers mounted at their production prefixes."""
    return app_factory(
        (agent_router, AGENT_PREFIX),
        (version_router, f"{API_V1_PREFIX}/version"),
        mode="server",
        agent_llm_api_key="sk-test",
    )


@pytest.fixture
def agent_client(app: FastAPI) -> TestClient:
    return TestClient(app)
