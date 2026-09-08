"""In-process agent for local mode: capability, the 409 gate, transport, token."""

import secrets
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent.capability import agent_capability
from pypsa_app.backend.services.agent.client import stream_turn
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.utils.agent_token import (
    TurnTokenData,
    mint_turn_token,
    verify_turn_token,
)

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


@pytest.fixture
def app(app_factory) -> FastAPI:
    """The agent router in local mode (the app_factory default)."""
    return app_factory((agent_router, AGENT_PREFIX))


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def _configure(
    db: Session, *, api_key: str = "sk-test", models: str | None = None
) -> None:
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, api_key)
    if models is not None:
        runtime_settings.set_value(db, runtime_settings.KEY_MODELS, models)


def test_local_configured_capability_is_ready_with_store_models(db: Session) -> None:
    _configure(db, models="m1,m2")
    cap = agent_capability(db)
    assert cap.state == "ready"
    assert cap.models == ["m1", "m2"]


def test_local_unconfigured_capability_is_unconfigured(db: Session) -> None:
    cap = agent_capability(db)
    assert cap.state == "unconfigured"
    assert cap.models == []


def test_local_configured_but_empty_models_is_unconfigured(db: Session) -> None:
    """An api_key with a models value that parses to empty must not enable chat,
    or a turn would hit an empty allowlist and hang the stream."""
    _configure(db, models=", ,")
    cap = agent_capability(db)
    assert cap.state == "unconfigured"
    assert cap.models == []


def test_local_empty_models_turn_start_returns_409(
    client: TestClient, db: Session
) -> None:
    _configure(db, models=", ,")
    created = client.post(f"{AGENT_PREFIX}/sessions/", json={"name": "c"})
    session_id = created.json()["id"]
    r = client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "hi"}
    )
    assert r.status_code == 409


def test_local_unconfigured_turn_start_returns_409(client: TestClient) -> None:
    session_id = client.post(f"{AGENT_PREFIX}/sessions/", json={"name": "c"}).json()[
        "id"
    ]
    r = client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "hi"}
    )
    assert r.status_code == 409
    assert "Settings" in r.json()["detail"]


def test_server_capability_matches_env(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Url + secret is still a precondition, and an env api key still enables."""
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    monkeypatch.setattr(settings_module.settings, "agent_llm_models", "env-a,env-b")
    monkeypatch.setattr(settings_module.settings, "agent_llm_api_key", "sk-env")

    monkeypatch.setattr(settings_module.settings, "agent_service_url", None)
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", None)
    off = agent_capability(db)
    assert off.state == "unavailable"
    assert off.models == ["env-a", "env-b"]

    monkeypatch.setattr(settings_module.settings, "agent_service_url", "http://agent")
    off_missing_secret = agent_capability(db)
    assert off_missing_secret.state == "unavailable"

    monkeypatch.setattr(settings_module.settings, "agent_service_url", None)
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "s")
    off_missing_url = agent_capability(db)
    assert off_missing_url.state == "unavailable"

    monkeypatch.setattr(settings_module.settings, "agent_service_url", "http://agent")
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "s")
    on = agent_capability(db)
    assert on.state == "ready"
    assert on.models == ["env-a", "env-b"]


def test_server_capability_unconfigured_with_empty_env_models(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An api key with no usable model must not read as ready."""
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    monkeypatch.setattr(settings_module.settings, "agent_service_url", "http://agent")
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "s")
    monkeypatch.setattr(settings_module.settings, "agent_llm_models", "")
    monkeypatch.setattr(settings_module.settings, "agent_llm_api_key", "sk-env")

    cap = agent_capability(db)
    assert cap.state == "unconfigured"
    assert cap.models == []


def test_server_capability_unconfigured_without_any_provider(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No env key and no stored override reads unconfigured, but models still
    reports the env list."""
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    monkeypatch.setattr(settings_module.settings, "agent_service_url", "http://agent")
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "s")
    monkeypatch.setattr(settings_module.settings, "agent_llm_models", "env-a,env-b")
    monkeypatch.setattr(settings_module.settings, "agent_llm_api_key", None)

    cap = agent_capability(db)
    assert cap.state == "unconfigured"
    assert cap.models == ["env-a", "env-b"]


def test_server_capability_ready_with_per_user_api_key(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A per-user stored api key readies the assistant with the env models."""
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    monkeypatch.setattr(settings_module.settings, "agent_service_url", "http://agent")
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "s")
    monkeypatch.setattr(settings_module.settings, "agent_llm_models", "env-a,env-b")
    monkeypatch.setattr(settings_module.settings, "agent_llm_api_key", None)

    user_id = uuid.uuid4()
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-user", user_id)

    cap = agent_capability(db, user_id)
    assert cap.state == "ready"
    assert cap.models == ["env-a", "env-b"]


def test_turn_token_round_trips_with_generated_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings_module.settings, "agent_service_secret", secrets.token_urlsafe(32)
    )
    user_id, turn_id = uuid.uuid4(), uuid.uuid4()
    token = mint_turn_token(user_id, turn_id)
    assert verify_turn_token(token) == TurnTokenData(user_id, turn_id)


async def test_stream_turn_local_uses_the_in_process_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Local drives the vendored agent app over ASGITransport, no service URL."""
    monkeypatch.setattr(settings_module.settings, "mode", "local")

    seen: dict = {}

    async def stub_app(scope, receive, send) -> None:
        seen["path"] = scope["path"]
        while True:
            message = await receive()
            if not message.get("more_body", False):
                break
        body = b'event: text-delta\ndata: {"delta": "Hi"}\n\nevent: done\ndata: {}\n\n'
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        await send({"type": "http.response.body", "body": body})

    import agent.main

    monkeypatch.setattr(agent.main, "app", stub_app)

    events = [event async for event in stream_turn({"session_id": "s"})]

    assert seen["path"] == "/turns"
    assert [(e.event, e.data) for e in events] == [
        ("text-delta", {"delta": "Hi"}),
        ("done", {}),
    ]
