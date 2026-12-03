"""The loop's SSE events: provider errors, rate limits, monitor halts and budgets."""

import json

import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from pypsa_app.backend.agent.loop import GENERIC_FAILURE, RATE_LIMITED
from pypsa_app.backend.schemas.agent import MessageFailure
from pypsa_app.backend.schemas.turn import (
    ModelConfig,
)
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.turn_sink import (
    Failed,
    History,
)
from tests.backend.agent.loop.helpers import (
    MONITOR_ID,
    _created,
    _exec_request,
    _request,
    _stub_networks,
)
from tests.support.agent import collect_events, make_turn, of, tool_calls
from tests.support.agent_llm import patch_build_model
from tests.support.agent_services import stub_service
from tests.support.settings import settings_override


async def test_provider_error_becomes_error_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stream_boom(messages, info: AgentInfo):
        msg = "rate limited"
        raise RuntimeError(msg)
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_boom))
    events = await collect_events(_request())
    failure = of(events, Failed)[0].failure
    assert events[-1] == Failed(failure)
    assert failure.message == GENERIC_FAILURE


async def test_provider_http_error_event_carries_its_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stream_refused(messages, info: AgentInfo):
        raise ModelHTTPError(
            status_code=401, model_name="llama3", body={"error": "bad key"}
        )
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_refused))
    events = await collect_events(_request())

    error = of(events, Failed)[0].failure
    assert error.kind == "provider"
    assert error.status == 401
    assert error.message == "The model provider refused the request (HTTP 401)."


async def test_a_429_becomes_the_rate_limit_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stream_limited(messages, info: AgentInfo):
        raise ModelHTTPError(
            status_code=429,
            model_name="llama3",
            body={"error": {"message": "cooldown"}},
        )
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_limited))
    events = await collect_events(_request())

    error = of(events, Failed)[0].failure
    assert error.message == RATE_LIMITED
    assert error.status == 429


async def test_a_long_provider_message_is_cut_to_500_characters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stream_refused(messages, info: AgentInfo):
        raise ModelHTTPError(
            status_code=400, model_name="llama3", body={"error": {"message": "x" * 900}}
        )
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_refused))
    events = await collect_events(_request())

    assert of(events, Failed)[0].failure.message == "x" * 500


@pytest.mark.parametrize(
    "body",
    [{"message": "model not allowed"}, {"error": {"message": "model not allowed"}}],
)
async def test_provider_http_error_event_carries_the_providers_message(
    monkeypatch: pytest.MonkeyPatch,
    body: dict,
) -> None:
    async def stream_refused(messages, info: AgentInfo):
        raise ModelHTTPError(status_code=400, model_name="llama3", body=body)
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_refused))
    events = await collect_events(_request())

    assert of(events, Failed)[0].failure.message == "model not allowed"


async def test_non_http_provider_failure_event_has_null_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stream_boom(messages, info: AgentInfo):
        msg = "connection reset"
        raise RuntimeError(msg)
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_boom))
    events = await collect_events(_request())

    error = of(events, Failed)[0].failure
    assert error.kind == "provider"
    assert error.status is None
    assert error.message == GENERIC_FAILURE
    assert "connection reset" not in error.message


async def test_unreachable_endpoint_becomes_error_event() -> None:
    request = make_turn(
        # Port 9 is unassigned locally, so the connection fails fast.
        model=ModelConfig(model="llama3", base_url="http://127.0.0.1:9/v1"),
    )
    events = await collect_events(request)
    assert isinstance(events[-1], Failed)
    assert events[-1].failure.message == GENERIC_FAILURE


async def test_run_config_monitor_halts_and_hides_every_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run_config dispatch that comes back with a monitor_id halts, the
    model's next request carries no tools at all and the halt notice, so it
    gets exactly one more request to report and end the turn."""
    stub_service(monkeypatch, turn_actions, "start_session_run", returns=_created())
    received_messages: list[list] = []
    received_info: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        received_messages.append(list(messages))
        received_info.append(info)
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched, I'll let you know."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    assert len(received_info) == 2
    assert len(received_info[0].function_tools) > 0
    assert received_info[1].function_tools == []
    instructions = received_messages[1][-1].instructions or ""
    assert (
        f"Tools are off for the rest of this turn: monitor {MONITOR_ID} armed on run "
        "config.yaml. Tell the user what is running and end your reply."
    ) in instructions
    assert len(tool_calls(events)) == 1
    assert isinstance(events[-1], History)


async def test_tool_call_budget_exhausted_yields_budget_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model that keeps calling a tool forever hits the per-turn budget
    instead of looping past it, and the stream reports why."""
    _stub_networks(monkeypatch)
    settings_override(agent_tool_call_budget=5)

    async def stream_model(messages, info: AgentInfo):
        yield {0: DeltaToolCall(name="list_networks", json_args="{}")}

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    assert len(tool_calls(events)) == 5
    error = of(events, Failed)[0]
    assert error == Failed(
        MessageFailure(
            kind="budget", message="Tool-call budget of 5 exhausted for this turn"
        )
    )
    assert events[-1] == error
    # Tool calls made before the budget ran out must still land in history and usage.
    [history] = of(events, History)
    assert history.messages
    assert events.index(history) < events.index(error)


async def test_tree_request_budget_exhausted_yields_budget_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model that keeps requesting past the tree budget ends the turn with a
    `budget` error naming the request budget, after usage."""
    monkeypatch.setattr("pypsa_app.backend.agent.deps.TREE_REQUEST_BUDGET", 3)
    _stub_networks(monkeypatch)

    async def stream_model(messages, info: AgentInfo):
        yield {0: DeltaToolCall(name="list_networks", json_args="{}")}

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    failed = of(events, Failed)[0]
    error = failed.failure
    assert events.index(of(events, History)[0]) < events.index(failed)
    assert error.kind == "budget"
    assert "Request budget of 3" in error.message
    assert events[-1] == failed


async def test_a_providers_detail_follows_its_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    detail = (
        "Invalid schema for function 'settle_spec': In context=('properties', "
        "'value'), schema must have a 'type' key."
    )

    async def stream_refused(messages, info: AgentInfo):
        raise ModelHTTPError(
            status_code=400,
            model_name="gpt-5.6-sol",
            body={"error": {"message": "ChatGPT API error: 400", "detail": detail}},
        )
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_refused))
    events = await collect_events(_request())

    assert of(events, Failed)[0].failure.message == f"ChatGPT API error: 400: {detail}"


async def test_a_providers_detail_alone_is_the_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stream_refused(messages, info: AgentInfo):
        raise ModelHTTPError(
            status_code=400, model_name="llama3", body={"detail": "bad tool schema"}
        )
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_refused))
    events = await collect_events(_request())

    assert of(events, Failed)[0].failure.message == "bad tool schema"
