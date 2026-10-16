"""Prompt evals: can a real model author a valid chart definition?

Marker `eval`, gated by `conftest.py` on EVAL_MODEL_URL/EVAL_MODEL_KEY/EVAL_MODEL.
Each case drives one turn through the real HTTP surface and asserts one `chart`
event that renders, matches the family's source and form and took at most two attempts.
"""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from pypsa_app.backend.models import Project
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.evals.test_exec_prompts import CASE_COUNT as EXEC_CASE_COUNT
from tests.evals.turns import TurnEvent, create_session, events_named, post_turn

RENDER_URL = f"{API_V1_PREFIX}/charts/render"
MAX_CREATE_ATTEMPTS = 2
# A family whose prompt does not pin one chart form (see the "vague" case in
# prompts.json) uses this sentinel instead of a specific source, form or series type.
ANY = "any"

FAMILIES: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "prompts.json").read_text()
)["families"]
CASE_COUNT = len(FAMILIES)  # one case per family


def _create_chart_attempts(events: list[TurnEvent]) -> int:
    return sum(
        1
        for event_name, data in events
        if event_name == "tool-call" and data.get("name") == "create_chart"
    )


async def _render(
    http: httpx.AsyncClient, project_id: str, definition: dict[str, Any]
) -> dict[str, Any]:
    """Re-render the event's definition, as the chat does when it draws the part."""
    got = await http.post(RENDER_URL, json={"project_id": project_id, **definition})
    assert got.status_code == 200, got.text
    return got.json()


@pytest.mark.parametrize("family", FAMILIES, ids=[f["name"] for f in FAMILIES])
async def test_family_produces_a_valid_chart(
    http: httpx.AsyncClient, project: Project, family: dict[str, Any]
) -> None:
    session_id = await create_session(http, str(project.id))
    events = await post_turn(http, session_id, family["prompt"])

    errors = events_named(events, "error")
    assert not errors, f"turn errored: {errors}"

    charts = events_named(events, "chart")
    assert len(charts) == 1, f"expected exactly one chart event, got {len(charts)}"

    attempts = _create_chart_attempts(events)
    assert attempts <= MAX_CREATE_ATTEMPTS, (
        f"create_chart needed {attempts} attempts, "
        f"more than the {MAX_CREATE_ATTEMPTS} budget"
    )

    definition = charts[0]["definition"]
    chart = await _render(http, str(project.id), definition)
    raw_series = chart["spec"]["option"].get("series")
    # `series` may be a single object rather than an array: wrap it so
    # series[0] below reads the object itself instead of raising KeyError.
    series = [raw_series] if isinstance(raw_series, dict) else list(raw_series or [])
    assert series, "chart option has no series"
    actual_type = series[0].get("type")

    print(
        f"[eval] {family['name']}: create_chart attempts={attempts}, "
        f"source={definition['source']!r}/{definition['form']!r} "
        f"(expected {family['expected_source']!r}/{family['expected_form']!r}), "
        f"series[0].type={actual_type!r} (expected {family['expected_series_type']!r})"
    )
    if family["expected_source"] != ANY:
        assert definition["source"] == family["expected_source"]
    if family["expected_form"] != ANY:
        assert definition["form"] == family["expected_form"]
    if family["expected_series_type"] != ANY:
        assert actual_type == family["expected_series_type"]
    else:
        assert actual_type, "series[0] has no type"


def test_eval_suite_is_skipped_without_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The default gate: no real credentials live here, so every case above
    must skip rather than run or error.

    Exempted by name from this directory's `eval` auto-mark (see
    `conftest.py`'s collection hook), so this is the one item under
    `tests/evals` the default `uv run pytest` still collects and runs. It
    proves the skip end to end -- a real nested run, not just an inspection
    of the marker wiring -- by clearing the three env vars and running
    `pytest tests/evals -m eval` in a subprocess, then reading the expected
    skip count back from its own output.
    """
    monkeypatch.delenv("EVAL_REPEATS", raising=False)
    monkeypatch.delenv("EVAL_MODEL_URL", raising=False)
    monkeypatch.delenv("EVAL_MODEL_KEY", raising=False)
    monkeypatch.delenv("EVAL_MODEL", raising=False)
    repo_root = Path(__file__).resolve().parents[2]

    result = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/evals", "-m", "eval", "-q"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    expected_skips = CASE_COUNT + EXEC_CASE_COUNT
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{expected_skips} skipped" in result.stdout, result.stdout
