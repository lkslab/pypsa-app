"""Shared assistant-connection seeding: a curated `AgentModel` row set plus
the `/models` fetch stub, so callers never seed the deleted `KEY_MODELS`
runtime setting or hand-roll an `httpx.Client` fake.

Seeding rows alone is not enough to make `allowed_models`/`agent_capability`
see them: `resolve_connection` also needs a resolved connection (an api key
via `runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, ...)` is
the simplest), and `allowed_models` fetches `/models` before trusting a row,
so a seeded test also calls `stub_models_fetch` -- with a payload naming the
seeded ids as available, or with no payload at all so a failed fetch falls
back to trusting every curated row.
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
    monkeypatch: pytest.MonkeyPatch, payload: dict | None = None
) -> dict:
    """Patch `httpx.Client` to serve `payload` from `/models`, counting fetches.

    `payload=None` fails every fetch instead (an unreachable endpoint), so
    `allowed_models`/`list_models` fall back to trusting every already-curated
    row as available with no described response.
    """
    calls = {"n": 0}

    class _Resp:
        def raise_for_status(self) -> None:
            pass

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

    monkeypatch.setattr("httpx.Client", _Client)
    return calls
