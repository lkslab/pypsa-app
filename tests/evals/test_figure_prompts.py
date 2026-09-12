"""Prompt evals: can a real model author a valid figure.json chart artifact?

Marker `eval`, gated by `conftest.py` on EVAL_MODEL_URL/EVAL_MODEL_KEY/
EVAL_MODEL (see its docstring). Each family case drives one turn through the
app's real HTTP surface -- POST /sessions, POST /sessions/{id}/messages, then
the SSE stream at GET /sessions/{id}/events -- the same path a browser takes,
in process (`app_factory`, local mode). A model that reaches for
`attach_figure` exercises the real back-channel upload and `validate_figure`
call, so a pass here means the whole authoring loop works against that
provider, not just the plumbing.

Each case asserts: exactly one `figure` SSE event, `media_type` "application/
json", the stored artifact passes `validate_figure`, its first series' type
matches the family's expectation, and the tool needed at most two
`attach_figure` attempts (pydantic-ai's own retry budget on that tool, so a
third attempt would have meant the model exhausted the retries validation
gives it). The stacked-area family gets a follow-up edit turn in the same
session, asserting the figure_id survives the re-attach and the new option
grew a `dataZoom` entry.

The one test that must survive the directory's `eval` auto-mark
(`test_eval_suite_is_skipped_without_credentials`) is a structural check, not
a prompt case: it proves the other nine stay out of a plain `uv run pytest`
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
from pypsa_app.backend.services.agent.figure_spec import SERIES_TYPES, validate_figure
from pypsa_app.backend.services.agent.figures import FIGURE_JSON_MAX_BYTES
from pypsa_app.backend.settings import API_V1_PREFIX

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
MAX_ATTACH_ATTEMPTS = 2
# A family whose prompt does not pin one chart form (see the "vague" case in
# prompts.json) uses this sentinel instead of a specific ECharts series type.
# The assertion loosens to "any real series type", not a coin flip on taste.
ANY_SERIES_TYPE = "any"

FAMILIES: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "prompts.json").read_text()
)["families"]
_STACKED_AREA = next(f for f in FAMILIES if f["name"] == "stacked_area_week")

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


def _attach_figure_attempts(events: list[TurnEvent]) -> int:
    return sum(
        1
        for event_name, data in events
        if event_name == "tool-call" and data.get("name") == "attach_figure"
    )


async def _fetch_and_validate(http: httpx.AsyncClient, session_id: str, figure_id: str):
    got = await http.get(f"{AGENT_PREFIX}/sessions/{session_id}/figures/{figure_id}")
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

    figures = _events_named(events, "figure")
    assert len(figures) == 1, f"expected exactly one figure event, got {len(figures)}"
    assert figures[0]["media_type"] == "application/json"

    attempts = _attach_figure_attempts(events)
    assert attempts <= MAX_ATTACH_ATTEMPTS, (
        f"attach_figure needed {attempts} attempts, "
        f"more than the {MAX_ATTACH_ATTEMPTS} budget"
    )

    spec = await _fetch_and_validate(http, session_id, figures[0]["figure_id"])
    raw_series = spec.option.get("series")
    # `series` may be a single object rather than an array (both are valid
    # ECharts shapes, and validate_figure accepts either) -- wrap it so
    # series[0] below reads the object itself instead of raising KeyError.
    series = [raw_series] if isinstance(raw_series, dict) else list(raw_series or [])
    assert series, "figure.json option has no series"
    actual_type = series[0].get("type")

    print(
        f"[eval] {family['name']}: attach_figure attempts={attempts}, "
        f"series[0].type={actual_type!r} (expected {family['expected_series_type']!r})"
    )
    if family["expected_series_type"] == ANY_SERIES_TYPE:
        assert actual_type in SERIES_TYPES, (
            f"series[0].type={actual_type!r} is not a real ECharts series type"
        )
    else:
        assert actual_type == family["expected_series_type"]


async def test_stacked_area_edit_keeps_the_figure_id(
    http: httpx.AsyncClient, project: Project
) -> None:
    session_id = await _create_session(http, str(project.id))

    first_events = await _post_turn(http, session_id, _STACKED_AREA["prompt"])
    assert not _events_named(first_events, "error")
    first_figures = _events_named(first_events, "figure")
    assert len(first_figures) == 1
    figure_id = first_figures[0]["figure_id"]

    edit_events = await _post_turn(http, session_id, _STACKED_AREA["edit_prompt"])
    assert not _events_named(edit_events, "error")
    edit_figures = _events_named(edit_events, "figure")
    assert len(edit_figures) == 1, (
        f"expected exactly one figure event on the edit turn, got {len(edit_figures)}"
    )
    assert edit_figures[0]["figure_id"] == figure_id, (
        "the edit re-attached under a new figure_id instead of replacing in place"
    )

    attempts = _attach_figure_attempts(edit_events)
    assert attempts <= MAX_ATTACH_ATTEMPTS

    spec = await _fetch_and_validate(http, session_id, figure_id)
    print(
        f"[eval] stacked_area_week edit: figure_id kept, "
        f"dataZoom present={bool(spec.option.get('dataZoom'))}"
    )
    assert spec.option.get("dataZoom"), "edited option has no dataZoom entry"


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

    expected_skips = len(FAMILIES) + 1  # one case per family, plus the edit case
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{expected_skips} skipped" in result.stdout, result.stdout
