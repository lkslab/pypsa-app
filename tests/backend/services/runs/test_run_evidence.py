"""Exact stored text of a failed job's evidence, how it is recognised and written."""

from __future__ import annotations

import uuid

import pytest

from pypsa_app.backend.models import RunJob, RunJobCauseClass, RunJobStatus
from pypsa_app.backend.services.runs.cause import Classification, SchedulerVerdict
from pypsa_app.backend.services.runs.evidence import (
    FailureFields,
    decide_failure,
    join_evidence,
    render_tail,
    render_verdict,
    starts_with_evidence,
    starts_with_tail,
    write_failure,
)
from tests.support import evidence

_TAIL_FIRST = "== tail of logs/a.log (last 4 of 4 bytes) ==\nboom"
_VERDICT_FIRST = (
    "== scheduler verdict (sacct job 5346061) ==\n"
    "State: OUT_OF_MEMORY\n"
    "ExitCode: 0:125\n"
    "Reason: None"
)


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        pytest.param(
            {"path": "logs/solve.log", "tail": "line a\nline b", "budget": 4096},
            "== tail of logs/solve.log (last 4096 bytes) ==\nline a\nline b",
            id="plain",
        ),
        pytest.param(
            {"path": "big.log", "tail": "b" * 4096, "budget": 4096, "size": 10240},
            "== tail of big.log (last 4096 of 10240 bytes) ==\n" + "b" * 4096,
            id="sized",
        ),
        pytest.param(
            {"path": "u.log", "tail": "é€", "budget": 5, "size": 9},
            "== tail of u.log (last 5 of 9 bytes) ==\né€",
            id="sized-multibyte-counts-bytes",
        ),
        pytest.param(
            {
                "path": "logs/s.out",
                "tail": "abc",
                "budget": 3,
                "size": 3,
                "scheduler_log": True,
                "scheduler_job_id": "5346061",
            },
            "== tail of logs/s.out (scheduler job 5346061, last 3 of 3 bytes) ==\nabc",
            id="scheduler-log",
        ),
        pytest.param(
            {
                "path": "logs/s.out",
                "tail": "abc",
                "budget": 3,
                "size": 3,
                "scheduler_log": True,
            },
            "== tail of logs/s.out (scheduler job None, last 3 of 3 bytes) ==\nabc",
            id="scheduler-log-without-id",
        ),
    ],
)
def test_render_tail(kwargs: dict, expected: str) -> None:
    assert render_tail(**kwargs) == expected


def test_render_verdict() -> None:
    verdict = SchedulerVerdict(
        job_id="5346061", state="OUT_OF_MEMORY", exit_code="0:125", reason=None
    )
    assert render_verdict(verdict) == _VERDICT_FIRST


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        pytest.param([], None, id="empty"),
        pytest.param(["one"], "one", id="one"),
        pytest.param(["one", "two"], "one\ntwo", id="two"),
    ],
)
def test_join_evidence(parts: list[str], expected: str | None) -> None:
    assert join_evidence(parts) == expected


@pytest.mark.parametrize(
    ("text", "tail", "evidence"),
    [
        pytest.param(None, False, False, id="none"),
        pytest.param("", False, False, id="empty"),
        pytest.param(
            "Traceback (most recent call last):\n  boom", False, False, id="traceback"
        ),
        pytest.param(_TAIL_FIRST, True, True, id="tail-first"),
        pytest.param(_VERDICT_FIRST, False, True, id="verdict-first"),
    ],
)
def test_predicates(text: str | None, *, tail: bool, evidence: bool) -> None:
    assert starts_with_tail(text) is tail
    assert starts_with_evidence(text) is evidence


_BARE = "Error in rule solve:"
_OOM = "MemoryError: out of memory"
_SOLVER_CAUSE = (
    "ValueError: Optimization failed: Status: warning. "
    "Termination condition: infeasible"
)
_NODE_FAIL = SchedulerVerdict(
    job_id="5346061", state="NODE_FAIL", exit_code="1:0", reason="Node failure"
)
_NODE_FAIL_CAUSE = "Slurm job 5346061 ended NODE_FAIL (exit code 1:0)"


@pytest.mark.parametrize(
    ("inputs", "expected"),
    [
        pytest.param(
            {}, FailureFields(None, _BARE, None), id="nothing-is-unclassified"
        ),
        pytest.param(
            {"parts": ["p"], "tails": [evidence.RULE_LOG_NOISE]},
            FailureFields("p", _BARE, Classification(None, RunJobCauseClass.UNKNOWN)),
            id="noise-is-unknown",
        ),
        pytest.param(
            {
                "exception": _OOM,
                "parts": ["p"],
                "tails": [evidence.RULE_LOG_SOLVER_INFEASIBLE],
            },
            FailureFields(
                "p", f"{_OOM}\n{_BARE}", Classification(_OOM, RunJobCauseClass.SOLVER)
            ),
            id="exception-is-the-one-head",
        ),
        pytest.param(
            {"parts": ["p"], "tails": [evidence.RULE_LOG_SOLVER_INFEASIBLE]},
            FailureFields(
                "p",
                f"{_SOLVER_CAUSE}\n{_BARE}",
                Classification(_SOLVER_CAUSE, RunJobCauseClass.SOLVER),
            ),
            id="tail-cause-heads-without-exception",
        ),
        pytest.param(
            {"parts": ["v"], "verdict": _NODE_FAIL},
            FailureFields(
                "v",
                f"{_NODE_FAIL_CAUSE}\n{_BARE}",
                Classification(_NODE_FAIL_CAUSE, RunJobCauseClass.SCHEDULER_INFRA),
            ),
            id="verdict-heads-without-either",
        ),
        pytest.param(
            {"exception": _OOM, "parts": ["p"], "tails": [evidence.RULE_LOG_OOM]},
            FailureFields(
                "p",
                f"{_OOM}\n{_BARE}",
                Classification(_OOM, RunJobCauseClass.RESOURCE_KILL),
            ),
            id="slurm-kill-tail-keeps-the-exception",
        ),
    ],
)
def test_decide_failure(inputs: dict, expected: FailureFields) -> None:
    defaults = {
        "exception": None,
        "parts": [],
        "traceback": None,
        "tails": [],
        "verdict": None,
    }
    assert decide_failure(message=_BARE, **{**defaults, **inputs}) == expected


def test_write_failure_without_classification_keeps_cause_and_class() -> None:
    row = RunJob(
        run_id=uuid.uuid4(),
        snakemake_job_id=1,
        rule="solve",
        status=RunJobStatus.FAILED,
        cause=_OOM,
        cause_class=RunJobCauseClass.RESOURCE_KILL,
    )

    write_failure(row, FailureFields("p", _BARE, None))

    assert (row.traceback, row.error_message, row.cause, row.cause_class) == (
        "p",
        _BARE,
        _OOM,
        RunJobCauseClass.RESOURCE_KILL,
    )
