"""The assistant hot path reads curated `AgentModel` rows only, run with `httpx.Client`
forbidden so a `/models` fetch fails."""

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.api.routes.version import router as version_router
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import AgentMessage
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent.turn_input import build_turn_input
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.support.agent import capture_opened_turns, networks_payload, seed_turn
from tests.support.agent_llm import forbid_http, seed_agent_models
from tests.support.users import add_project, admin_user

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
VERSION_PATH = f"{API_V1_PREFIX}/version"


@pytest.fixture(autouse=True)
def _off_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    forbid_http(monkeypatch)


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Applied on both database legs, so `db`-only tests run in this mode too."""
    return {"mode": "server", "agent_llm_api_key": "sk-test"}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return (
        (agent_router, AGENT_PREFIX),
        (version_router, VERSION_PATH),
    )


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def test_the_hot_path_runs_off_rows_with_http_forbidden(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    seed_agent_models(db, "m1", "m2")
    opened = capture_opened_turns(monkeypatch)
    project = add_project(db, admin_user(db))

    version = client.get(VERSION_PATH).json()
    assert version["agent"] == "ready"
    assert version["agent_models"] == ["m1", "m2"]

    created = client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "chat", "model": "m2", "project_id": str(project.id)},
    )
    assert created.status_code == 201
    session_id = created.json()["id"]

    posted = client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "hi"}
    )
    assert posted.status_code == 200
    assert len(opened) == 1

    message = db.scalars(
        select(AgentMessage).where(AgentMessage.id == opened[0].message_id)
    ).one()
    request = build_turn_input(
        db, message, networks_payload(db, message.session.project)
    )
    assert request.model.model == "m2"


def test_without_rows_the_assistant_is_unconfigured_and_the_claim_503s(
    client: TestClient, db: Session
) -> None:
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")

    assert client.get(VERSION_PATH).json()["agent"] == "unconfigured"

    message = seed_turn(db)
    with pytest.raises(UnavailableError, match="No assistant model"):
        build_turn_input(db, message, networks_payload(db, message.session.project))
