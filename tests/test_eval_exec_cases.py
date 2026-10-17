"""The exec eval cases, proven against their truths without a model.

Each `reference_script` runs like `run_python` in a seeded workdir and its
`ANSWER:` line must pass `grade`, so an eval failure means the model, not the fixture.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from tests.evals.exec_cases import (
    EXEC_CASES,
    ExecCase,
    config_truth,
    exec_network,
    grade,
    seed_exec_project,
)
from tests.evals.turns import answer_text


def test_case_ids_are_unique() -> None:
    ids = [case.id for case in EXEC_CASES]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("case", EXEC_CASES, ids=[c.id for c in EXEC_CASES])
def test_reference_script_matches_truth(case: ExecCase, tmp_path: Path) -> None:
    seed_exec_project(tmp_path)

    run = subprocess.run(
        [sys.executable, "-c", case.reference_script],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert run.returncode == 0, run.stderr
    truth = case.truth(exec_network(), tmp_path)
    assert grade(case, run.stdout, truth), (run.stdout, truth)


def test_config_truth_matches_the_seeded_tree(tmp_path: Path) -> None:
    seed_exec_project(tmp_path)

    assert config_truth(tmp_path) == frozenset(
        {
            "config/config.default.yaml",
            "config/test/config.validator.yaml",
            "config.custom.yaml",
        }
    )


def test_grade_rejects_a_wrong_answer() -> None:
    case = next(c for c in EXEC_CASES if c.family == "statistics")
    assert not grade(case, "ANSWER: 1", 1000.0)
    assert grade(case, "noise\nANSWER: 1,005 MW", 1000.0)
    assert not grade(case, "no answer line", 1000.0)


def test_answer_text_separates_steps_split_by_a_tool_call() -> None:
    case = EXEC_CASES[0]
    events = [
        ("text-delta", {"delta": "Let me load "}),
        ("text-delta", {"delta": "the network."}),
        ("tool-call", {"name": "run_python"}),
        ("tool-result", {"name": "run_python", "summary": "ok"}),
        ("text-delta", {"delta": "ANSWER: 7292.13"}),
    ]

    text = answer_text(events)

    assert text.startswith("Let me load the network.")
    assert grade(case, text, 7292.13)
