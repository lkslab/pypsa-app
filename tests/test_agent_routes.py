"""Agent route authorization and back-channel behavior."""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.models import Report, User, UserRole
from pypsa_app.backend.utils.agent_token import mint_turn_token


@pytest.fixture
def app(app_factory) -> FastAPI:
    """The agent router mounted directly, with the agent settings that the
    token helpers (which read the module singleton) need to be configured.
    """
    return app_factory(
        (agent_router, "/agent"),
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
    )


@pytest.fixture
def agent_client(app: FastAPI) -> TestClient:
    return TestClient(app)


def add_user(db: Session, role: UserRole = UserRole.USER) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role)
    db.add(user)
    db.commit()
    return user


def test_backchannel_rejects_bad_token(agent_client: TestClient) -> None:
    r = agent_client.post(
        "/agent/reports",
        json={"name": "R", "markdown": "## A\nx"},
        headers={"Authorization": "Bearer garbage"},
    )
    assert r.status_code == 401


def test_backchannel_creates_report(agent_client: TestClient, db: Session) -> None:
    test_user = add_user(db)
    token = mint_turn_token(test_user.id, uuid.uuid4())
    r = agent_client.post(
        "/agent/reports",
        json={"name": "Capacity study", "markdown": "## Findings\nWind dominates."},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    report = db.get(Report, uuid.UUID(body["report_id"]))
    assert report is not None
    assert report.user_id == test_user.id
    assert report.content["sections"][0]["title"] == "Findings"


def test_backchannel_lists_networks(agent_client: TestClient, db: Session) -> None:
    test_user = add_user(db)
    token = mint_turn_token(test_user.id, uuid.uuid4())
    r = agent_client.get(
        "/agent/networks", headers={"Authorization": f"Bearer {token}"}
    )
    assert r.status_code == 200
    assert isinstance(r.json(), list)
