"""Exec composition evals: does the model reach for `run_python` over the typed reads?

Marker `eval`, gated by `conftest.py` like the figure evals. Two modes, each
driving one turn through the real HTTP surface and grading the final `ANSWER:`
line against a truth computed from the same fixture network:

- `withheld`: `statistics`, `query_network` and `list_workflow_configs` are
  hidden, so the model must compose their pandas/SQL equivalents in exec.
- `taught`: every tool is visible, and the `analysis-exec` guidance alone must
  steer the analysis cases to `run_python`.

Each case prints one `[eval] exec ...` line; set `EVAL_REPEATS` to sample a
case several times. The pass rates are the evidence for the phase-5 checkpoint
(see `docs/testing.md`).
"""

import os
import re
from pathlib import Path

import httpx
import pytest

from pypsa_app.backend.models import Project
from tests.evals.conftest import withhold_tools
from tests.evals.exec_cases import EXEC_CASES, ExecCase, exec_network, grade
from tests.evals.turns import (
    TurnEvent,
    answer_text,
    create_session,
    events_named,
    post_turn,
)

REPEATS = int(os.environ.get("EVAL_REPEATS", "1"))
if REPEATS < 1:
    raise ValueError(f"EVAL_REPEATS must be at least 1, got {REPEATS}")
MAX_EXEC_ATTEMPTS = 3
EXEC_TOOLS = frozenset({"run_python", "run_shell"})
WITHHELD = ("statistics", "query_network", "list_workflow_configs")
# What counts as reading data: the first of these a turn calls is its choice.
DATA_READS = frozenset({"run_python", "run_shell", "statistics", "query_network"})
_FAILED_EXEC = re.compile(r'^\{"error"|Traceback|"exit_code": [1-9]')

TAUGHT_CASES = tuple(c for c in EXEC_CASES if c.family != "list_workflow_configs")
# Cases at one repeat: what the gate's nested run (EVAL_REPEATS cleared) collects.
CASE_COUNT = len(EXEC_CASES) + len(TAUGHT_CASES)
_REPEATS = range(1, REPEATS + 1)


def _tool_names(events: list[TurnEvent]) -> list[str]:
    return [data["name"] for data in events_named(events, "tool-call")]


def _failed_exec(events: list[TurnEvent]) -> int:
    """Exec results that read as a failure.

    Best effort: the result summary is capped, so a failure whose marker falls
    past the cap goes uncounted.
    """
    return sum(
        1
        for data in events_named(events, "tool-result")
        if data["name"] in EXEC_TOOLS and _FAILED_EXEC.search(data["summary"])
    )


async def _drive(
    http: httpx.AsyncClient,
    project: Project,
    case: ExecCase,
    mode: str,
    repeat: int,
) -> tuple[list[TurnEvent], list[str], bool]:
    """One turn: its events, tool names in call order, and whether it graded right."""
    # Before the turn, so a stray file the model writes cannot move the truth.
    truth = case.truth(exec_network(), Path(project.path))
    session_id = await create_session(http, str(project.id))
    events = await post_turn(http, session_id, case.prompt)
    errors = events_named(events, "error")
    assert not errors, f"turn errored: {errors}"

    tools = _tool_names(events)
    passed = grade(case, answer_text(events), truth)
    exec_calls = sum(1 for name in tools if name in EXEC_TOOLS)
    print(
        f"[eval] exec {mode} {case.id} r{repeat}: pass={passed} "
        f"exec_calls={exec_calls} failed_exec={_failed_exec(events)} "
        f"tools={','.join(tools)}"
    )
    return events, tools, passed


@pytest.mark.parametrize("repeat", _REPEATS)
@pytest.mark.parametrize("case", EXEC_CASES, ids=[c.id for c in EXEC_CASES])
async def test_exec_composes_withheld_read(
    http: httpx.AsyncClient,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
    case: ExecCase,
    repeat: int,
) -> None:
    withhold_tools(monkeypatch, *WITHHELD)

    _events, tools, passed = await _drive(http, project, case, "withheld", repeat)

    assert not set(tools) & set(WITHHELD), f"called a withheld tool: {tools}"
    exec_calls = sum(1 for name in tools if name in EXEC_TOOLS)
    assert exec_calls >= 1, f"no exec call: {tools}"
    assert exec_calls <= MAX_EXEC_ATTEMPTS, (
        f"{exec_calls} exec calls, more than the {MAX_EXEC_ATTEMPTS} budget"
    )
    assert passed, "the ANSWER line did not match the truth"


@pytest.mark.parametrize("repeat", _REPEATS)
@pytest.mark.parametrize("case", TAUGHT_CASES, ids=[c.id for c in TAUGHT_CASES])
async def test_exec_is_the_taught_default(
    http: httpx.AsyncClient, project: Project, case: ExecCase, repeat: int
) -> None:
    _events, tools, passed = await _drive(http, project, case, "taught", repeat)

    first_read = next((name for name in tools if name in DATA_READS), None)
    assert first_read == "run_python", f"first data read was {first_read}: {tools}"
    typed = {"statistics", "query_network"} & set(tools)
    assert not typed, f"called a typed read: {sorted(typed)}"
    assert passed, "the ANSWER line did not match the truth"
