"""Local-mode agent over ASGI: capability, the 409 gate, transport, token."""

import asyncio
import json
import secrets
import uuid
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from sqlalchemy.orm import Session

import agent.jobs as agent_jobs
import pypsa_app.backend.settings as settings_module
from agent.tools import agent
from agent_contract.schemas import TurnRequest
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.auth.credentials import (
    ScopedCredential,
    mint_scoped_credential,
    verify_scoped_credential,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent import llm
from pypsa_app.backend.services.agent.capability import agent_capability
from pypsa_app.backend.services.agent.client import start_agent_turn
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent_llm import seed_agent_models, stub_models_fetch
from tests.helpers.users import add_project, admin_user

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


@pytest.fixture
def app(app_factory) -> FastAPI:
    """The agent router in local mode (the app_factory default)."""
    return app_factory((agent_router, AGENT_PREFIX))


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.fixture(autouse=True)
def _isolate_discovery(monkeypatch: pytest.MonkeyPatch):
    """Empty the discovery cache each side of a test and default the fetch to
    fail, so a seeded row counts as available and no test reaches a real
    provider or leaks cache state across api keys."""
    llm._discovery_cache.clear()
    stub_models_fetch(monkeypatch)
    yield
    llm._discovery_cache.clear()


def _configure(
    db: Session, *, api_key: str = "sk-test", models: tuple[str, ...] = ()
) -> None:
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, api_key)
    if models:
        seed_agent_models(db, *models)


def test_local_configured_capability_is_ready_with_store_models(db: Session) -> None:
    _configure(db, models=("m1", "m2"))
    cap = agent_capability(db)
    assert cap.state == "ready"
    assert cap.models == ["m1", "m2"]


def test_local_unconfigured_capability_is_unconfigured(db: Session) -> None:
    cap = agent_capability(db)
    assert cap.state == "unconfigured"
    assert cap.models == []


def test_local_configured_but_no_curated_models_is_unconfigured(db: Session) -> None:
    """An api_key with no curated model must not enable chat, or a turn would
    hit an empty allowlist and hang the stream."""
    _configure(db)
    cap = agent_capability(db)
    assert cap.state == "unconfigured"
    assert cap.models == []


def test_local_empty_models_turn_start_returns_409(
    client: TestClient, db: Session
) -> None:
    _configure(db)
    project = add_project(db, admin_user(db))
    created = client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "c", "project_id": str(project.id)},
    )
    session_id = created.json()["id"]
    r = client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "hi"}
    )
    assert r.status_code == 409


def test_local_unconfigured_turn_start_returns_409(
    client: TestClient, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    session_id = client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "c", "project_id": str(project.id)},
    ).json()["id"]
    r = client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "hi"}
    )
    assert r.status_code == 409
    assert "Admin > Models" in r.json()["detail"]


def test_server_capability_matches_env(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Url + secret is still a precondition, and an env api key still enables.

    `unavailable` never fetches or reports models, curated or not, since the
    service being off is the whole story.
    """
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    monkeypatch.setattr(settings_module.settings, "agent_llm_api_key", "sk-env")
    seed_agent_models(db, "env-a", "env-b")

    monkeypatch.setattr(settings_module.settings, "agent_service_url", None)
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", None)
    off = agent_capability(db)
    assert off.state == "unavailable"
    assert off.models == []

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


def test_server_capability_unconfigured_with_no_curated_models(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An api key with no curated model must not read as ready."""
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    monkeypatch.setattr(settings_module.settings, "agent_service_url", "http://agent")
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "s")
    monkeypatch.setattr(settings_module.settings, "agent_llm_api_key", "sk-env")

    cap = agent_capability(db)
    assert cap.state == "unconfigured"
    assert cap.models == []


def test_server_capability_unconfigured_without_any_provider(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No env key and no stored override reads unconfigured, and reports no
    models since no connection resolves to trust the curated rows against."""
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    monkeypatch.setattr(settings_module.settings, "agent_service_url", "http://agent")
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "s")
    monkeypatch.setattr(settings_module.settings, "agent_llm_api_key", None)
    seed_agent_models(db, "env-a", "env-b")

    cap = agent_capability(db)
    assert cap.state == "unconfigured"
    assert cap.models == []


def test_turn_token_round_trips_with_generated_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings_module.settings, "agent_service_secret", secrets.token_urlsafe(32)
    )
    user_id, project_id, turn_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    token = mint_scoped_credential(user_id, project_id, turn_id, kind="turn")
    assert verify_scoped_credential(token) == ScopedCredential(
        user_id, project_id, turn_id, "turn"
    )


@respx.mock
@pytest.mark.usefixtures("agent_asgi")
async def test_start_agent_turn_local_runs_through_the_asgi_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A local-mode turn goes over HTTP to the real agent app: the exact
    TurnRequest reaches `turn_events`, the turn token rides the back channel
    and the push, and the pushed events end in a final batch."""
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    networks = respx.get("http://app/api/v1/agent/networks").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "path": "networks/a.record",
                    "name": "scenario-a",
                    "solved": False,
                    "run_id": None,
                    "snapshots": None,
                    "bus_carriers": [],
                    "countries": [],
                    "ref": ':network{id="networks/a.record"}',
                }
            ],
        )
    )
    batches: list[dict[str, Any]] = []
    finished = asyncio.Event()

    def ack(request: httpx.Request) -> httpx.Response:
        batch = json.loads(request.content)
        batches.append(batch)
        if batch["final"]:
            finished.set()
        top = batch["events"][-1]["seq"] if batch["events"] else 0
        return httpx.Response(200, json={"acked_seq": top, "cancel": False})

    push = respx.post("http://app/api/v1/agent/turns/m/push").mock(side_effect=ack)
    seen: list[TurnRequest] = []
    real_turn_events = agent_jobs.turn_events

    def spy(request: TurnRequest, **kwargs: Any) -> Any:
        seen.append(request)
        return real_turn_events(request, **kwargs)

    monkeypatch.setattr(agent_jobs, "turn_events", spy)

    async def stream_model(messages: list[ModelMessage], info: AgentInfo) -> Any:
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="list_networks", json_args="{}")}
        else:
            yield "You have one network."

    request = TurnRequest.model_validate(
        {
            "session_id": "s",
            "message_id": "m",
            "user_id": "u1",
            "prompt": "who are you",
            "roles": {"chat": {"model": "m", "api_key": "k", "base_url": "http://llm"}},
            "app": {"base_url": "http://app", "turn_token": "tok-123"},
            "project": {
                "project_id": "p1",
                "workflow_url": "http://repo",
                "workdir": "/data/projects/p1",
            },
        }
    )
    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await start_agent_turn(request)
        await asyncio.wait_for(finished.wait(), 10)

    names = [e["event"] for b in batches for e in b["events"]]
    assert "tool-call" in names
    assert "done" not in names
    assert batches[-1]["final"] == "complete"
    assert seen == [request]
    assert networks.calls.last.request.headers["authorization"] == "Bearer tok-123"
    assert push.calls.last.request.headers["authorization"] == "Bearer tok-123"
