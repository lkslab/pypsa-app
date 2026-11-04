"""Shared assistant-connection test seams."""

from collections.abc import Callable

import pytest
from pydantic_ai.models import Model
from sqlalchemy.orm import Session

from pypsa_app.backend.models import AgentModel
from pypsa_app.backend.schemas.turn import ModelConfig


def patch_build_model(
    monkeypatch: pytest.MonkeyPatch,
    model: Model | Callable[[ModelConfig], Model],
) -> None:
    """Patch `agent.model.build_model`, the one seam every turn, title, compaction
    and subagent goes through.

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


def forbid_http(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace `httpx.Client` with a class whose constructor raises, so off-network
    tests fail on the first call."""

    class _Forbidden:
        def __init__(self, *args: object, **kwargs: object) -> None:
            msg = "this test runs off the network"
            raise AssertionError(msg)

    monkeypatch.setattr("httpx.Client", _Forbidden)
