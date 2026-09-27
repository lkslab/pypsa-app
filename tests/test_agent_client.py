"""Agent service SSE client."""

import hashlib
import json
import sys
from collections.abc import AsyncIterator

import httpx
import pytest
import respx
from pydantic_ai.models.test import TestModel

import pypsa_app.backend.settings as settings_module
from agent.contract import TurnRequest
from agent.title import title_agent
from pypsa_app.backend.services.agent.client import (
    AgentServiceError,
    request_title,
    run_figure_script,
    stream_cell_run,
    stream_turn,
)

SSE_BODY = 'event: text-delta\ndata: {"delta": "Hi"}\n\nevent: done\ndata: {}\n\n'


def _turn_request(**overrides: object) -> TurnRequest:
    payload = {
        "session_id": "s",
        "message_id": "m",
        "user_id": "u1",
        "prompt": "hi",
        "model": {"model": "claude", "base_url": "http://llm"},
        "app": {"base_url": "http://app", "turn_token": "t"},
        **overrides,
    }
    return TurnRequest.model_validate(payload)


@pytest.fixture(autouse=True)
def _agent_url(monkeypatch) -> None:
    # Server mode exercises the HTTP transport these tests mock with respx.
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    monkeypatch.setattr(
        settings_module.settings, "agent_service_url", "http://agent:8000"
    )


@respx.mock
async def test_stream_turn_parses_events() -> None:
    respx.post("http://agent:8000/turns").mock(
        return_value=httpx.Response(
            200, text=SSE_BODY, headers={"content-type": "text/event-stream"}
        )
    )
    events = [e async for e in stream_turn(_turn_request())]
    assert [(e.event, e.data) for e in events] == [
        ("text-delta", {"delta": "Hi"}),
        ("done", {}),
    ]


@respx.mock
async def test_stream_turn_flushes_trailing_event_without_blank_line() -> None:
    body = 'event: text-delta\ndata: {"delta": "Hi"}\n\nevent: done\ndata: {}\n'
    respx.post("http://agent:8000/turns").mock(
        return_value=httpx.Response(
            200, text=body, headers={"content-type": "text/event-stream"}
        )
    )
    events = [e async for e in stream_turn(_turn_request())]
    assert [(e.event, e.data) for e in events] == [
        ("text-delta", {"delta": "Hi"}),
        ("done", {}),
    ]


@respx.mock
async def test_stream_turn_posts_the_request_model_dump() -> None:
    """Server mode posts exactly `request.model_dump(mode="json")`, not some
    hand-rolled dict, so a field the model adds is never silently dropped."""
    route = respx.post("http://agent:8000/turns").mock(
        return_value=httpx.Response(
            200, text=SSE_BODY, headers={"content-type": "text/event-stream"}
        )
    )
    request = _turn_request()
    _ = [e async for e in stream_turn(request)]
    assert route.called
    assert json.loads(route.calls[0].request.content) == request.model_dump(mode="json")


@respx.mock
async def test_unreachable_maps_to_503() -> None:
    respx.post("http://agent:8000/turns").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(AgentServiceError) as err:
        _ = [e async for e in stream_turn(_turn_request())]
    assert err.value.status_code == 503


@respx.mock
async def test_upstream_error_maps_to_502() -> None:
    respx.post("http://agent:8000/turns").mock(
        return_value=httpx.Response(500, text="boom")
    )
    with pytest.raises(AgentServiceError) as err:
        _ = [e async for e in stream_turn(_turn_request())]
    assert err.value.status_code == 502


def _figure_payload(tmp_path, script: str) -> dict:
    return {
        "user_id": "u1",
        "script": script,
        "exec": {
            "python": sys.executable,
            "timeout": 30,
            "output_cap": 100_000,
            "default_repo_url": "https://example.com/wf.git",
            "dryrun_timeout": 30,
            "report_run_timeout": 600,
        },
        "project": {
            "project_id": "p1",
            "workflow_url": None,
            "workdir": str(tmp_path),
            "networks": [],
        },
    }


async def test_run_figure_script_local_runs_a_real_script_through_local_executor(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    script = (
        "import json\nimport sys\n"
        "with open(sys.argv[1], 'w') as f:\n"
        "    json.dump({'version': 1, 'option': {}, 'datasets': {}}, f)\n"
    )

    result = await run_figure_script(_figure_payload(tmp_path, script))

    assert result["ok"] is True
    assert json.loads(result["figure_json"]) == {
        "version": 1,
        "option": {},
        "datasets": {},
    }


@respx.mock
async def test_run_figure_script_unreachable_maps_to_503() -> None:
    respx.post("http://agent:8000/figures/run").mock(
        side_effect=httpx.ConnectError("boom")
    )
    with pytest.raises(AgentServiceError) as err:
        await run_figure_script({})
    assert err.value.status_code == 503


@respx.mock
async def test_run_figure_script_upstream_error_maps_to_502() -> None:
    respx.post("http://agent:8000/figures/run").mock(
        return_value=httpx.Response(500, text="boom")
    )
    with pytest.raises(AgentServiceError) as err:
        await run_figure_script({})
    assert err.value.status_code == 502


def _hash(code: str) -> str:
    return hashlib.sha256(code.rstrip("\n").encode()).hexdigest()


def _cells_payload(tmp_path, cells: list[dict]) -> dict:
    return {
        "user_id": "u1",
        "cells": cells,
        "exec": {
            "python": sys.executable,
            "timeout": 30,
            "output_cap": 100_000,
            "default_repo_url": "https://example.com/wf.git",
            "dryrun_timeout": 30,
            "report_run_timeout": 30,
        },
        "project": {
            "project_id": "p1",
            "workflow_url": None,
            "workdir": str(tmp_path),
            "networks": [],
        },
    }


async def test_stream_cell_run_local_runs_two_cells_through_local_executor(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    cells = [
        {"index": 0, "hash": _hash("print('hi')"), "code": "print('hi')"},
        {"index": 1, "hash": _hash("1 + 1"), "code": "1 + 1"},
    ]

    events = [e async for e in stream_cell_run(_cells_payload(tmp_path, cells))]

    assert [e["event"] for e in events] == ["started", "cell", "started", "cell", "end"]
    assert events[1]["ok"] is True
    assert events[3]["ok"] is True
    assert events[-1] == {"event": "end", "outcome": "done", "detail": None}


@respx.mock
async def test_stream_cell_run_unreachable_maps_to_503() -> None:
    respx.post("http://agent:8000/cells/run").mock(
        side_effect=httpx.ConnectError("boom")
    )
    with pytest.raises(AgentServiceError) as err:
        _ = [e async for e in stream_cell_run({})]
    assert err.value.status_code == 503


@respx.mock
async def test_stream_cell_run_upstream_error_maps_to_502() -> None:
    respx.post("http://agent:8000/cells/run").mock(
        return_value=httpx.Response(500, text="boom")
    )
    with pytest.raises(AgentServiceError) as err:
        _ = [e async for e in stream_cell_run({})]
    assert err.value.status_code == 502


@respx.mock
async def test_stream_cell_run_parses_ndjson_lines() -> None:
    body = (
        '{"event": "cell", "index": 0, "hash": "h", "ok": true, "outputs": []}\n'
        '{"event": "end", "outcome": "done", "detail": null}\n'
    )
    respx.post("http://agent:8000/cells/run").mock(
        return_value=httpx.Response(
            200, text=body, headers={"content-type": "application/x-ndjson"}
        )
    )
    events = [e async for e in stream_cell_run({})]
    assert [e["event"] for e in events] == ["cell", "end"]


@respx.mock
async def test_stream_cell_run_timeout_maps_to_504() -> None:
    respx.post("http://agent:8000/cells/run").mock(
        side_effect=httpx.ReadTimeout("boom")
    )
    with pytest.raises(AgentServiceError) as err:
        _ = [e async for e in stream_cell_run({})]
    assert err.value.status_code == 504


@respx.mock
async def test_stream_cell_run_mid_stream_drop_closes_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transport error partway through the NDJSON body maps to 502 and still
    closes the underlying response, rather than leaking the connection."""
    closed: list[bool] = []
    original_aclose = httpx.Response.aclose

    async def _tracking_aclose(self: httpx.Response) -> None:
        closed.append(True)
        await original_aclose(self)

    monkeypatch.setattr(httpx.Response, "aclose", _tracking_aclose)

    async def _broken_lines() -> AsyncIterator[str]:
        yield '{"event": "cell", "index": 0, "hash": "h", "ok": true, "outputs": []}'
        raise httpx.RemoteProtocolError("connection dropped mid-stream")

    respx.post("http://agent:8000/cells/run").mock(
        return_value=httpx.Response(
            200, headers={"content-type": "application/x-ndjson"}
        )
    )
    monkeypatch.setattr(httpx.Response, "aiter_lines", lambda self: _broken_lines())

    with pytest.raises(AgentServiceError) as err:
        _ = [e async for e in stream_cell_run({})]
    assert err.value.status_code == 502
    assert closed  # closed at least once, never left dangling open


async def test_stream_cell_run_local_validation_failure_maps_to_502(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The local branch's `CellRunRequest.model_validate` failure maps to the
    same 502 the HTTP branch's upstream-error case does."""
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    with pytest.raises(AgentServiceError) as err:
        _ = [e async for e in stream_cell_run({})]
    assert err.value.status_code == 502


async def test_stream_cell_run_local_executor_error_maps_to_503(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """A busy or failed-to-start sandbox (`ExecutorError`) maps to 503 with
    its own detail, mirroring the agent service's own `/cells/run` route
    rather than surfacing as an unexplained run failure."""
    monkeypatch.setattr(settings_module.settings, "mode", "local")

    import agent.cell_run
    from agent.executor import ExecutorError

    async def _boom(*args: object, **kwargs: object):
        msg = "sandbox busy"
        raise ExecutorError(msg)
        yield  # pragma: no cover - unreachable, keeps this an async generator

    monkeypatch.setattr(agent.cell_run, "run_cells", _boom)

    with pytest.raises(AgentServiceError) as err:
        _ = [e async for e in stream_cell_run(_cells_payload(tmp_path, []))]
    assert err.value.status_code == 503
    assert err.value.detail == "sandbox busy"


def _title_payload() -> dict:
    return {
        "model": {"model": "test-model", "api_key": "k", "base_url": "http://unused"},
        "user_text": "How much storage do we need?",
        "assistant_text": "It depends on the resolution.",
    }


async def test_request_title_local_runs_through_title_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    with title_agent.override(model=TestModel(custom_output_text='"Storage Needs."')):
        title = await request_title(_title_payload())

    assert title == "Storage Needs"


@respx.mock
async def test_request_title_unreachable_maps_to_503() -> None:
    respx.post("http://agent:8000/titles").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(AgentServiceError) as err:
        await request_title(_title_payload())
    assert err.value.status_code == 503


@respx.mock
async def test_request_title_upstream_error_maps_to_502() -> None:
    respx.post("http://agent:8000/titles").mock(
        return_value=httpx.Response(500, text="boom")
    )
    with pytest.raises(AgentServiceError) as err:
        await request_title(_title_payload())
    assert err.value.status_code == 502


@respx.mock
async def test_request_title_server_returns_title_field() -> None:
    respx.post("http://agent:8000/titles").mock(
        return_value=httpx.Response(200, json={"title": "Storage Needs"})
    )
    title = await request_title(_title_payload())
    assert title == "Storage Needs"
