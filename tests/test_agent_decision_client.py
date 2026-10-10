"""request_decision against a mocked server URL."""

from typing import Any

import httpx
import pytest
import respx

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.services.agent.client import request_decision
from pypsa_app.backend.services.agent.errors import DecisionError


def _payload() -> dict[str, Any]:
    return {
        "model": {"kind": "chat", "model": "claude", "base_url": "http://llm"},
        "state": "s",
        "questions": {
            "stale": {"type": "noul", "instructions": "Is it stale?"},
        },
        "subject_id": "sess-1",
    }


@pytest.fixture
def _server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    monkeypatch.setattr(
        settings_module.settings, "agent_service_url", "http://agent:8000"
    )


@respx.mock
@pytest.mark.usefixtures("_server")
async def test_server_returns_response_body() -> None:
    body = {"answers": {}, "cost": 0.5}
    respx.post("http://agent:8000/decisions").mock(
        return_value=httpx.Response(200, json=body)
    )
    assert await request_decision(_payload()) == body


@respx.mock
@pytest.mark.usefixtures("_server")
async def test_server_non_2xx_carries_detail() -> None:
    respx.post("http://agent:8000/decisions").mock(
        return_value=httpx.Response(502, json={"detail": "could not decide"})
    )
    with pytest.raises(DecisionError) as err:
        await request_decision(_payload())
    assert err.value.status_code == 502
    assert "could not decide" in str(err.value)


@respx.mock
@pytest.mark.usefixtures("_server")
async def test_server_transport_error_maps_to_decision_error() -> None:
    respx.post("http://agent:8000/decisions").mock(
        side_effect=httpx.ConnectError("boom")
    )
    with pytest.raises(DecisionError):
        await request_decision(_payload())


@respx.mock
@pytest.mark.usefixtures("_server")
async def test_server_non_json_success_body_maps_to_decision_error() -> None:
    respx.post("http://agent:8000/decisions").mock(
        return_value=httpx.Response(200, text="<html>gateway</html>")
    )
    with pytest.raises(DecisionError):
        await request_decision(_payload())


@respx.mock
@pytest.mark.usefixtures("_server")
async def test_server_422_detail_does_not_echo_the_api_key() -> None:
    respx.post("http://agent:8000/decisions").mock(
        return_value=httpx.Response(
            422, json={"detail": [{"loc": ["body"], "input": {"api_key": "sk-secret"}}]}
        )
    )
    with pytest.raises(DecisionError) as err:
        await request_decision(_payload())
    assert "sk-secret" not in str(err.value)
