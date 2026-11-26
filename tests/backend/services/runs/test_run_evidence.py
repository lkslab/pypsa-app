"""Exact stored text of a failed job's evidence, and how it is recognised."""

from __future__ import annotations

import pytest

from pypsa_app.backend.services.runs.cause import SchedulerVerdict
from pypsa_app.backend.services.runs.evidence import (
    join_evidence,
    render_tail,
    render_verdict,
    starts_with_evidence,
    starts_with_tail,
)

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
