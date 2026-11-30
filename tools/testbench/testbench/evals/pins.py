"""The pin set a batch runs under, and the key of one trial within it."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from functools import cache
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from testbench.evals.personas import Persona
    from testbench.evals.retrieval.gold import GoldCase

UNKNOWN = "unknown"
_LOCAL_SHA = re.compile(r"\+g([0-9a-f]+)")
_TESTBENCH_DIR = Path(__file__).resolve().parents[2]


class Pins(BaseModel):
    """What a trial's result depends on besides the persona."""

    model_config = ConfigDict(frozen=True)

    app_commit: str
    assistant_model: str
    sim_model: str
    judge_model: str
    testbench_version: str


@cache
def testbench_version() -> str:
    """The commit that last touched the testbench, else the package version."""
    try:
        done = subprocess.run(
            ["git", "log", "-1", "--format=%H", "--", "."],  # noqa: S607
            cwd=_TESTBENCH_DIR,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        done = None
    sha = done.stdout.strip() if done is not None else ""
    if sha:
        return sha
    try:
        return metadata.version("testbench")
    except metadata.PackageNotFoundError:
        return UNKNOWN


def commit_from_version(version: str | None) -> str | None:
    """The `+g<sha>` local part of the app's version string, else the string."""
    if not version:
        return None
    match = _LOCAL_SHA.search(version)
    return match.group(1) if match else version


def resolve_pins(
    *,
    version: dict[str, Any],
    app_commit_flag: str | None,
    checkout_sha: str | None,
    assistant_model_flag: str | None,
    settings_model: str | None,
    sim_model: str,
    judge_model: str | None,
) -> Pins:
    """Each pin from its first source: the flag, the launched checkout or
    settings, then the version endpoint's body."""
    models = version.get("agent_models") or []
    return Pins(
        app_commit=app_commit_flag
        or checkout_sha
        or commit_from_version(version.get("version"))
        or UNKNOWN,
        assistant_model=assistant_model_flag
        or settings_model
        or (str(models[0]) if models else UNKNOWN),
        sim_model=sim_model,
        judge_model=judge_model or sim_model,
        testbench_version=testbench_version(),
    )


def trial_key(persona: Persona, pins: Pins, index: int) -> str:
    """sha256 over the drawn persona, the pin set and the trial index."""
    canonical = json.dumps(
        {
            "persona": persona.model_dump(mode="json"),
            "pins": pins.model_dump(mode="json"),
            "index": index,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def retrieval_trial_key(case: GoldCase, pins: Pins, index: int) -> str:
    """sha256 over the gold case, the pin set and the trial index."""
    canonical = json.dumps(
        {
            "case": case.model_dump(mode="json"),
            "pins": pins.model_dump(mode="json"),
            "index": index,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()
