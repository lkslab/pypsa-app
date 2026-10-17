"""Exec composition evals: does the model answer data questions with an exec read?

Gated by `conftest.py` like the chart evals. Every tool is visible, so the
`analysis-exec` guidance alone must make the first data read `run_python` or
`run_shell`. Each turn's final `ANSWER:` line is graded against a truth from
the fixture network. Set `EVAL_REPEATS` to sample a case several times.
"""

import os
import re
from pathlib import Path

import httpx
import pytest

from pypsa_app.backend.models import Project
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
RETIRED = frozenset({"statistics", "query_network", "list_workflow_configs"})
# The first of these a turn calls is its choice of data read.
DATA_READS = EXEC_TOOLS | {"read_file"}
_FAILED_EXEC = re.compile(r'^\{"error"|Traceback|"exit_code": [1-9]')

# Cases collected by the gate's nested run, which clears EVAL_REPEATS.
CASE_COUNT = len(EXEC_CASES)
_REPEATS = range(1, REPEATS + 1)


def _tool_names(events: list[TurnEvent]) -> list[str]:
    return [data["name"] for data in events_named(events, "tool-call")]


def _failed_exec(events: list[TurnEvent]) -> int:
    """Exec results that read as a failure, best effort since summaries are capped."""
    return sum(
        1
        for data in events_named(events, "tool-result")
        if data["name"] in EXEC_TOOLS and _FAILED_EXEC.search(data["summary"])
    )


async def _drive(
    http: httpx.AsyncClient,
    project: Project,
    case: ExecCase,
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
        f"[eval] exec {case.id} r{repeat}: pass={passed} "
        f"exec_calls={exec_calls} failed_exec={_failed_exec(events)} "
        f"tools={','.join(tools)}"
    )
    return events, tools, passed


@pytest.mark.parametrize("repeat", _REPEATS)
@pytest.mark.parametrize("case", EXEC_CASES, ids=[c.id for c in EXEC_CASES])
async def test_exec_answers_with_an_exec_read(
    http: httpx.AsyncClient, project: Project, case: ExecCase, repeat: int
) -> None:
    _events, tools, passed = await _drive(http, project, case, repeat)

    assert not RETIRED & set(tools), f"called a retired tool: {tools}"
    first_read = next((name for name in tools if name in DATA_READS), None)
    assert first_read in EXEC_TOOLS, f"first data read was {first_read}: {tools}"
    exec_calls = sum(1 for name in tools if name in EXEC_TOOLS)
    assert exec_calls <= MAX_EXEC_ATTEMPTS, (
        f"{exec_calls} exec calls, more than the {MAX_EXEC_ATTEMPTS} budget"
    )
    assert passed, "the ANSWER line did not match the truth"
