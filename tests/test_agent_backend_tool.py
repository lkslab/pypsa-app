"""The `add_backend` tool: its local-mode gate, the flag's plumbing and its impl."""

import httpx
import pytest
import respx

from agent_contract.schemas import AppConfig, ModelConfig, TurnRequest
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.loop import _turn_deps
from pypsa_app.backend.agent.runs_tools import add_backend_impl
from tests.helpers.agent import tool_names
from tests.helpers.back_channel import refusal

BACKENDS = "http://app:8000/api/v1/agent/backends"


def _deps(http: httpx.AsyncClient, *, local_mode: bool) -> TurnDeps:
    return TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        local_mode=local_mode,
    )


@pytest.mark.parametrize("local_mode", [True, False])
async def test_add_backend_is_offered_only_in_local_mode(*, local_mode: bool) -> None:
    async with httpx.AsyncClient() as http:
        deps = _deps(http, local_mode=local_mode)
        assert ("add_backend" in await tool_names(deps)) is local_mode


async def test_turn_deps_default_to_server_mode() -> None:
    async with httpx.AsyncClient() as http:
        assert TurnDeps(app_base_url="u", turn_token="t", http=http).local_mode is False


@pytest.mark.parametrize("local_mode", [True, False])
async def test_turn_request_flag_reaches_the_deps(*, local_mode: bool) -> None:
    request = TurnRequest(
        session_id="s",
        message_id="m",
        user_id="u",
        prompt="hi",
        roles={"chat": ModelConfig(model="test", base_url="http://llm")},
        app=AppConfig(base_url="http://app:8000/", turn_token="tok"),
        local_mode=local_mode,
    )
    async with httpx.AsyncClient() as http:
        assert _turn_deps(request, http, None).local_mode is local_mode


@respx.mock
async def test_add_backend_impl_returns_the_created_body() -> None:
    body = {
        "name": "z3",
        "entry": "- {name: z3, type: slurm-ssh, host: z3}",
        "profile_found": True,
        "profile_hint": None,
    }
    route = respx.post(BACKENDS).mock(return_value=httpx.Response(201, json=body))
    async with httpx.AsyncClient() as http:
        result = await add_backend_impl(
            _deps(http, local_mode=True), "z3", remote_root="/scratch/me"
        )

    assert result == body
    assert (
        route.calls.last.request.content
        == b'{"alias":"z3","name":null,"remote_root":"/scratch/me"}'
    )


@respx.mock
async def test_add_backend_impl_returns_a_refusal_as_an_error() -> None:
    respx.post(BACKENDS).mock(
        return_value=refusal(400, "ssh z3 failed: Host key verification failed.")
    )
    async with httpx.AsyncClient() as http:
        result = await add_backend_impl(_deps(http, local_mode=True), "z3")

    assert result == {"error": "ssh z3 failed: Host key verification failed."}
