"""Shared assistant-connection test seams.

`seed_agent_models` curates the `AgentModel` rows reads see, so unit tests never stub
`/models`. `patch_build_model` is the in-process model seam, `stub_llm_endpoint` fakes
the provider endpoint, `forbid_http` fails any outbound `httpx.Client`.
"""

import json as jsonlib
from collections.abc import Callable
from typing import Self

import httpx
import pytest
from pydantic_ai.models import Model
from sqlalchemy.orm import Session

from pypsa_app.backend.models import AgentModel
from pypsa_app.backend.schemas.turn import ModelConfig


def patch_build_model(
    monkeypatch: pytest.MonkeyPatch,
    model: Model | Callable[[ModelConfig], Model],
) -> None:
    """Patch `agent.model.build_model`, the one seam every turn, title, compaction,
    decision and subagent goes through.

    A bare `Model` answers every config, a callable maps the `ModelConfig` to a model.
    """
    build = model if callable(model) else lambda _config: model
    monkeypatch.setattr("pypsa_app.backend.agent.model.build_model", build)


def seed_agent_models(db: Session, *ids: str, default: str | None = None) -> None:
    """Insert one enabled `AgentModel` row per id, `default` (or `ids[0]`)
    starred as the one default row."""
    default_id = default if default is not None else ids[0]
    for model_id in ids:
        db.add(AgentModel(id=model_id, is_default=model_id == default_id))
    db.commit()


def stub_llm_endpoint(
    monkeypatch: pytest.MonkeyPatch,
    payload: dict | None = None,
    probes: dict[str, str | None] | None = None,
    *,
    models_status: int = 200,
    probe_status: int = 400,
) -> dict:
    """Patch `httpx.Client` into one endpoint fake, `GET .../models` serving `payload`
    and `POST .../chat/completions` answering the probe.

    `payload=None` fails every request. `probes` maps a model id to its outcome, `None`
    or absent succeeds and a string refuses with it as the body (HTTP `probe_status`).
    `models_status` is the `/models` status. `calls` records `n` fetches, `probes` ids
    and `auth` headers.
    """
    outcomes = probes or {}
    calls: dict = {"n": 0, "probes": [], "auth": []}

    class _Resp:
        def __init__(self, status_code: int = 200, text: str = "") -> None:
            self.status_code = status_code
            self.text = text
            self.is_success = 200 <= status_code < 300

        def raise_for_status(self) -> None:
            if not self.is_success:
                request = httpx.Request("POST", "http://stub")
                raise httpx.HTTPStatusError(
                    self.text,
                    request=request,
                    response=httpx.Response(
                        self.status_code, text=self.text, request=request
                    ),
                )

        def json(self) -> dict:
            assert payload is not None
            return payload

    class _Client:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> bool:
            return False

        def get(self, url: str, headers: dict | None = None) -> _Resp:
            calls["n"] += 1
            calls["auth"].append((headers or {}).get("Authorization"))
            if payload is None:
                raise httpx.ConnectError("stubbed: no endpoint in tests")
            return _Resp(models_status, jsonlib.dumps(payload))

        def post(
            self,
            url: str,
            headers: dict | None = None,
            json: dict | None = None,
            **kwargs: object,
        ) -> _Resp:
            model_id = (json or {}).get("model", "")
            calls["probes"].append(model_id)
            calls["auth"].append((headers or {}).get("Authorization"))
            if payload is None:
                raise httpx.ConnectError("stubbed: no endpoint in tests")
            refusal = outcomes.get(model_id)
            if refusal is None:
                return _Resp(200, "{}")
            return _Resp(probe_status, refusal)

    monkeypatch.setattr("httpx.Client", _Client)
    return calls


def forbid_http(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace `httpx.Client` with a class whose constructor raises, so off-network
    tests fail on the first call."""

    class _Forbidden:
        def __init__(self, *args: object, **kwargs: object) -> None:
            msg = "this test runs off the network"
            raise AssertionError(msg)

    monkeypatch.setattr("httpx.Client", _Forbidden)


def stub_decision_post(
    monkeypatch: pytest.MonkeyPatch,
    payload: dict | None,
    *,
    status: int = 200,
    raw_body: str | None = None,
    error: Exception | None = None,
) -> dict:
    """Patch `httpx.Client` and `httpx.AsyncClient` so a Decisions-API POST answers
    `payload`.

    `payload=None` raises `httpx.ConnectError`, `error` raises that exception, `status`
    is the HTTP status and `raw_body` replaces the body with text that fails `json()`.
    `calls` records `n`, and the last `url`, `auth` and `body`.
    """
    calls: dict = {"n": 0, "url": None, "auth": None, "body": None}

    class _Resp:
        def __init__(self) -> None:
            self.status_code = status
            self.text = raw_body if raw_body is not None else jsonlib.dumps(payload)
            self.is_success = 200 <= status < 300

        def raise_for_status(self) -> None:
            if not self.is_success:
                request = httpx.Request("POST", "http://stub")
                raise httpx.HTTPStatusError(
                    self.text,
                    request=request,
                    response=httpx.Response(status, text=self.text, request=request),
                )

        def json(self) -> dict:
            if raw_body is not None:
                return jsonlib.loads(raw_body)
            return payload or {}

    def _record(url: str, headers: dict | None, json: dict | None) -> _Resp:
        calls["n"] += 1
        calls["url"] = url
        calls["auth"] = (headers or {}).get("Authorization")
        calls["body"] = json
        if error is not None:
            raise error
        if payload is None:
            raise httpx.ConnectError("stubbed: no endpoint in tests")
        return _Resp()

    class _Client:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> bool:
            return False

        def post(
            self,
            url: str,
            headers: dict | None = None,
            json: dict | None = None,
            **kwargs: object,
        ) -> _Resp:
            return _record(url, headers, json)

    class _AsyncClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> bool:
            return False

        async def post(
            self,
            url: str,
            headers: dict | None = None,
            json: dict | None = None,
            **kwargs: object,
        ) -> _Resp:
            return _record(url, headers, json)

    monkeypatch.setattr("httpx.Client", _Client)
    monkeypatch.setattr("httpx.AsyncClient", _AsyncClient)
    return calls
