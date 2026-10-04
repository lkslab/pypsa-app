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
) -> dict:
    """Patch `httpx.Client` into one endpoint fake: `GET .../models` serves
    `payload`, `POST .../chat/completions` answers the probe.

    `payload=None` fails every request instead (an unreachable endpoint), so
    `allowed_models`/`list_models` fall back to trusting every already-curated
    row as available with no described response, and every probe fails too.

    `probes` maps a model id to its probe outcome: `None` or an absent id
    succeeds, a string refuses with that string as the provider's response
    body (HTTP 400). `calls["n"]` counts fetches, `calls["probes"]` lists the
    probed model ids in order, failed attempts against an unreachable
    endpoint included.
    """
    outcomes = probes or {}
    calls: dict = {"n": 0, "probes": []}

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
            if payload is None:
                raise httpx.ConnectError("stubbed: no endpoint in tests")
            return _Resp()

        def post(
            self,
            url: str,
            headers: dict | None = None,
            json: dict | None = None,
            **kwargs: object,
        ) -> _Resp:
            model_id = (json or {}).get("model", "")
            calls["probes"].append(model_id)
            if payload is None:
                raise httpx.ConnectError("stubbed: no endpoint in tests")
            refusal = outcomes.get(model_id)
            if refusal is None:
                return _Resp(200, "{}")
            return _Resp(400, refusal)

    monkeypatch.setattr("httpx.Client", _Client)
    return calls
