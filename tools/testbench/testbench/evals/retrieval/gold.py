"""Testbench-side mirror of the knowledge package's gold export.

The testbench does not import the app. `load_gold` runs the app's
`python -m knowledge.gold_set` against `TESTBENCH_APP_REPO` and parses its JSON.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, field_validator

if TYPE_CHECKING:
    from pathlib import Path


class GoldError(Exception):
    """The app's gold export failed, carrying its stderr."""


class _Mirror(BaseModel):
    model_config = ConfigDict(extra="ignore")


class GoldFact(_Mirror):
    card: str | None = None
    section: str | None = None
    key: str | None = None
    anchor: str | None = None
    claim: str


class RegistryQuery(_Mirror):
    table: str
    country: str
    year: int | None = None
    technology: str | None = None
    scenario: str | None = None


class GoldCase(_Mirror):
    id: str
    model: str
    kind: str
    tier: str = "capability"
    question: str
    cards: list[str] = []
    must_not: list[str] = []
    facts: list[GoldFact] = []
    units: list[str] = []
    queries: list[RegistryQuery] = []


class GoldSet(_Mirror):
    model: str
    digest: str
    cases: list[GoldCase]
    cards: dict[str, str | None]
    technologies: dict[str, str] = {}

    @field_validator("cards", mode="before")
    @classmethod
    def _flatten(cls, value: Any) -> Any:
        """The export nests each anchor as `{"anchor": ...}`."""
        if isinstance(value, dict):
            return {
                k: v.get("anchor") if isinstance(v, dict) else v
                for k, v in value.items()
            }
        return value


def load_gold(app_repo: Path, model: str, root: Path | None = None) -> GoldSet:
    """Run the app's gold export for `model` and parse it."""
    cmd = [sys.executable, "-m", "knowledge.gold_set", "--model", model]
    if root is not None:
        cmd += ["--root", str(root)]
    env = {**os.environ, "PYTHONPATH": str(app_repo / "src")}
    done = subprocess.run(  # noqa: S603
        cmd, env=env, capture_output=True, text=True, check=False
    )
    if done.returncode != 0:
        raise GoldError(done.stderr)
    return GoldSet.model_validate_json(done.stdout)
