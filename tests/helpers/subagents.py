"""Fixture subagent config, the one place a test-only subagent registers.

No production subagent registers on `main`. `fixture_config` is the config
every subagent test exercises the registry, grants and prompt rendering
against, wired to the module-level registry through `registered_fixture`.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from pydantic import BaseModel

from agent.subagents import (
    ArtifactsGrant,
    DispatchGrant,
    FiguresGrant,
    KnowledgeGrant,
    ShellGrant,
    SubagentConfig,
    WorkdirReadGrant,
    WorkdirWriteGrant,
    register,
    unregister,
)


class FixtureInput(BaseModel):
    question: str
    detail: str = ""


class FixtureBrief(BaseModel):
    summary: str
    confidence: str


def fixture_config(**overrides: Any) -> SubagentConfig[FixtureInput]:
    """A fully-granted, fully-overridable test-only subagent config."""
    defaults: dict[str, Any] = {
        "name": "fixture_scout",
        "description": "Test-only scout that answers one question.",
        "instructions": "Answer the question using only the granted resources.",
        "grants": (
            KnowledgeGrant(),
            WorkdirReadGrant(prefixes=("results/",)),
            WorkdirWriteGrant(prefixes=("notes/",)),
            ShellGrant(),
            ArtifactsGrant(),
            FiguresGrant(),
            DispatchGrant(),
        ),
        "input_model": FixtureInput,
        "output_model": FixtureBrief,
    }
    defaults.update(overrides)
    return SubagentConfig(**defaults)


@pytest.fixture
def registered_fixture() -> Iterator[SubagentConfig[FixtureInput]]:
    """Register a `fixture_config()`, yield it, unregister on teardown."""
    config = fixture_config()
    register(config)
    try:
        yield config
    finally:
        unregister(config.name)
