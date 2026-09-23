"""Prompt evals: can a real model author a valid figure.json chart artifact?

Marker `eval`, gated by `conftest.py` on EVAL_MODEL_URL/EVAL_MODEL_KEY/
EVAL_MODEL (see its docstring). Each family case drives one turn through the
app's real HTTP surface -- POST /sessions, POST /sessions/{id}/messages, then
the SSE stream at GET /sessions/{id}/events -- the same path a browser takes,
in process (`app_factory`, local mode). A model that reaches for
`create_figure` runs its own script through the real sandbox and the real
`/project-figures` back channel's `validate_figure` call, so a pass here
means the whole authoring loop works against that provider, not just the
plumbing.

Each case asserts: exactly one `custom-figure` SSE event, the stored bundle's
figure.json passes `validate_figure`, its first series' type matches the
family's expectation, and the tool needed at most two `create_figure`
attempts (pydantic-ai's own retry budget on that tool -- one retry round --
so a third attempt would have meant the model exhausted it).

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
from pypsa_app.backend.services.figure_bundles import FIGURE_JSON_MAX_BYTES
from pypsa_app.backend.services.figure_spec import SERIES_TYPES, validate_figure
from pypsa_app.backend.settings import API_V1_PREFIX

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
PROJECTS_PREFIX = f"{API_V1_PREFIX}/projects"
MAX_CREATE_ATTEMPTS = 2
# A family whose prompt does not pin one chart form (see the "vague" case in
# prompts.json) uses this sentinel instead of a specific ECharts series type.
# The assertion loosens to "any real series type", not a coin flip on taste.
ANY_SERIES_TYPE = "any"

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

    Mirrors the parsing `services/agent/client.py::stream_turn` does for the
    server-mode agent service, just against this app's own `/events` route
    instead. A real streaming GET against the live server (see
    `conftest.py::live_base_url`), not a buffered one: the turn runs as a
    background task on the server's own event loop, so consuming the stream
    here is what lets it make progress at all.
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


def _create_figure_attempts(events: list[TurnEvent]) -> int:
    return sum(
        1
        for event_name, data in events
        if event_name == "tool-call" and data.get("name") == "create_figure"
    )


async def _fetch_and_validate(http: httpx.AsyncClient, project_id: str, figure_id: str):
    got = await http.get(
        f"{PROJECTS_PREFIX}/{project_id}/figures/{figure_id}/figure.json"
    )
    assert got.status_code == 200, got.text
    return validate_figure(got.content, max_bytes=FIGURE_JSON_MAX_BYTES)


@pytest.mark.parametrize("family", FAMILIES, ids=[f["name"] for f in FAMILIES])
async def test_family_produces_a_valid_figure(
    http: httpx.AsyncClient, project: Project, family: dict[str, Any]
) -> None:
    session_id = await _create_session(http, str(project.id))
    events = await _post_turn(http, session_id, family["prompt"])

    errors = _events_named(events, "error")
    assert not errors, f"turn errored: {errors}"

    figures = _events_named(events, "custom-figure")
    assert len(figures) == 1, (
        f"expected exactly one custom-figure event, got {len(figures)}"
    )

    attempts = _create_figure_attempts(events)
    assert attempts <= MAX_CREATE_ATTEMPTS, (
        f"create_figure needed {attempts} attempts, "
        f"more than the {MAX_CREATE_ATTEMPTS} budget"
    )

    spec = await _fetch_and_validate(http, str(project.id), figures[0]["figure_id"])
    raw_series = spec.option.get("series")
    # `series` may be a single object rather than an array (both are valid
    # ECharts shapes, and validate_figure accepts either) -- wrap it so
    # series[0] below reads the object itself instead of raising KeyError.
    series = [raw_series] if isinstance(raw_series, dict) else list(raw_series or [])
    assert series, "figure.json option has no series"
    actual_type = series[0].get("type")

    print(
        f"[eval] {family['name']}: create_figure attempts={attempts}, "
        f"series[0].type={actual_type!r} (expected {family['expected_series_type']!r})"
    )
    if family["expected_series_type"] == ANY_SERIES_TYPE:
        assert actual_type in SERIES_TYPES, (
            f"series[0].type={actual_type!r} is not a real ECharts series type"
        )
    else:
        assert actual_type == family["expected_series_type"]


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
