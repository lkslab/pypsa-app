"""Shared assistant-connection seeding, a curated `AgentModel` row set plus
the `/models` fetch stub, so callers never seed the deleted `KEY_MODELS`
runtime setting or hand-roll an `httpx.Client` fake.

Seeding rows alone is not enough to make `allowed_models`/`agent_capability`
see them. `resolve_connection` also needs a resolved connection (an api key
via `runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, ...)` is
the simplest), and `allowed_models` fetches `/models` (to bootstrap an empty
table) before reading the rows, so a seeded test also calls
`stub_models_fetch`, with a payload or with none so every fetch fails; every
enabled row is allowed either way.
"""

import json as jsonlib
from typing import Self

import httpx
import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.models import AgentModel


def seed_agent_models(db: Session, *ids: str, default: str | None = None) -> None:
    """Insert one enabled `AgentModel` row per id, `default` (or `ids[0]`)
    starred as the one default row."""
    default_id = default if default is not None else ids[0]
    for model_id in ids:
        db.add(AgentModel(id=model_id, is_default=model_id == default_id))
    db.commit()


def stub_models_fetch(
    monkeypatch: pytest.MonkeyPatch,
    payload: dict | None = None,
    probes: dict[str, str | None] | None = None,
    *,
    models_status: int = 200,
    probe_status: int = 400,
) -> dict:
    """Patch `httpx.Client` into one endpoint fake: `GET .../models` serves
    `payload`, `POST .../chat/completions` answers the probe.

    `payload=None` fails every request instead (an unreachable endpoint), so
    `allowed_models`/`list_models` fall back to trusting every already-curated
    row as available with no described response, and every probe fails too.

    `probes` maps a model id to its probe outcome: `None` or an absent id
    succeeds, a string refuses with that string as the provider's response
    body (HTTP `probe_status`, 400 by default). `models_status` is the status
    `GET .../models` answers with, the payload serialised as the body.
    `calls["n"]` counts fetches, `calls["probes"]` lists the probed model ids
    in order, failed attempts against an unreachable endpoint included, and
    `calls["auth"]` records every request's Authorization header.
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


def stub_decision_post(
    monkeypatch: pytest.MonkeyPatch,
    payload: dict | None,
    *,
    status: int = 200,
    raw_body: str | None = None,
) -> dict:
    """Patch `httpx.Client` so a Decisions-API `POST` answers `payload`.

    `payload=None` raises `httpx.ConnectError` instead. `status` is the HTTP
    status, the payload serialised as the body. `raw_body` replaces that body
    with literal text whose `json()` raises `ValueError`. `calls["url"]`,
    `calls["auth"]` (the Authorization header, None without one) and
    `calls["body"]` record the last request.
    """
    calls: dict = {"url": None, "auth": None, "body": None}

    class _Resp:
        def __init__(self) -> None:
            self.status_code = status
            self.text = raw_body if raw_body is not None else jsonlib.dumps(payload)
            self.is_success = 200 <= status < 300

        def json(self) -> dict:
            if raw_body is not None:
                return jsonlib.loads(raw_body)
            return payload or {}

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
            calls["url"] = url
            calls["auth"] = (headers or {}).get("Authorization")
            calls["body"] = json
            if payload is None:
                raise httpx.ConnectError("stubbed: no endpoint in tests")
            return _Resp()

    monkeypatch.setattr("httpx.Client", _Client)
    return calls
