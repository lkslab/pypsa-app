"""Prompt evals: can a real model author a valid stored chart?

Marker `eval`, gated by `conftest.py` on EVAL_MODEL_URL/EVAL_MODEL_KEY/
EVAL_MODEL (see its docstring). Each family case drives one turn through the
app's real HTTP surface -- POST /sessions, POST /sessions/{id}/messages, then
the SSE stream at GET /sessions/{id}/events -- the same path a browser takes,
in process (`app_factory`, local mode), against a project holding one solved
network record. A model that reaches for `create_chart` stores a recipe call
through the real `/agent/charts` back channel, whose own validation and render
lint refuse a bad call, so a pass here means the whole authoring loop works
against that provider, not just the plumbing.

Each case asserts: exactly one `chart` SSE event, the stored chart renders
through `GET /charts/{id}`, its recipe and first series type match the
family's expectation, and the tool needed at most two `create_chart` attempts
(one refusal-and-retry round).

The one test that must survive the directory's `eval` auto-mark
(`test_eval_suite_is_skipped_without_credentials`) is a structural check, not
a prompt case: it proves the other cases stay out of a plain `uv run pytest`
by actually running them in a subprocess with no credentials and reading
back "skipped" from the result, rather than trusting the marker wiring by
inspection alone.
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

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
CHARTS_PREFIX = f"{API_V1_PREFIX}/charts"
MAX_CREATE_ATTEMPTS = 2
# A family whose prompt does not pin one chart form (see the "vague" case in
# prompts.json) uses this sentinel instead of a specific recipe or series type.
ANY = "any"

FAMILIES: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "prompts.json").read_text()
)["families"]

TurnEvent = tuple[str, dict[str, Any]]


@pytest.fixture
async def http(live_base_url: str):
    """A real network client against the live server, see `live_base_url`."""
    async with httpx.AsyncClient(base_url=live_base_url, timeout=60.0) as client:
        yield client


async def _create_session(http: httpx.AsyncClient, project_id: str) -> str:
    r = await http.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "eval", "project_id": project_id},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _post_turn(
    http: httpx.AsyncClient, session_id: str, prompt: str
) -> list[TurnEvent]:
    """Post one prompt and collect every SSE event of the turn, in order.

    Parses this app's own `/events` route: a real streaming GET against the
    live server (see `conftest.py::live_base_url`), not a buffered one.
    """
    started = await http.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": prompt}
    )
    assert started.status_code == 200, started.text
    message_id = started.json()["message_id"]

    events: list[TurnEvent] = []
    async with http.stream(
        "GET",
        f"{AGENT_PREFIX}/sessions/{session_id}/events",
        params={"message": message_id},
    ) as response:
        assert response.status_code == 200, await response.aread()
        event_name = ""
        async for line in response.aiter_lines():
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:") and event_name:
                events.append((event_name, json.loads(line[len("data:") :].strip())))
    return events


def _events_named(events: list[TurnEvent], name: str) -> list[dict[str, Any]]:
    return [data for event_name, data in events if event_name == name]


def _create_chart_attempts(events: list[TurnEvent]) -> int:
    return sum(
        1
        for event_name, data in events
        if event_name == "tool-call" and data.get("name") == "create_chart"
    )


async def _fetch_chart(http: httpx.AsyncClient, chart_id: str) -> dict[str, Any]:
    got = await http.get(f"{CHARTS_PREFIX}/{chart_id}")
    assert got.status_code == 200, got.text
    return got.json()


@pytest.mark.parametrize("family", FAMILIES, ids=[f["name"] for f in FAMILIES])
async def test_family_produces_a_valid_chart(
    http: httpx.AsyncClient, project: Project, family: dict[str, Any]
) -> None:
    session_id = await _create_session(http, str(project.id))
    events = await _post_turn(http, session_id, family["prompt"])

    errors = _events_named(events, "error")
    assert not errors, f"turn errored: {errors}"

    charts = _events_named(events, "chart")
    assert len(charts) == 1, f"expected exactly one chart event, got {len(charts)}"

    attempts = _create_chart_attempts(events)
    assert attempts <= MAX_CREATE_ATTEMPTS, (
        f"create_chart needed {attempts} attempts, "
        f"more than the {MAX_CREATE_ATTEMPTS} budget"
    )

    chart = await _fetch_chart(http, charts[0]["chart_id"])
    raw_series = chart["spec"]["option"].get("series")
    # `series` may be a single object rather than an array: wrap it so
    # series[0] below reads the object itself instead of raising KeyError.
    series = [raw_series] if isinstance(raw_series, dict) else list(raw_series or [])
    assert series, "chart option has no series"
    actual_type = series[0].get("type")

    print(
        f"[eval] {family['name']}: create_chart attempts={attempts}, "
        f"recipe={chart['recipe']!r} (expected {family['expected_recipe']!r}), "
        f"series[0].type={actual_type!r} (expected {family['expected_series_type']!r})"
    )
    if family["expected_recipe"] != ANY:
        assert chart["recipe"] == family["expected_recipe"]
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

    expected_skips = len(FAMILIES)  # one case per family
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{expected_skips} skipped" in result.stdout, result.stdout
