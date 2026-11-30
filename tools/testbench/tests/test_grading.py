"""Grading an interview against its `expect` block, on fixed evidence."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

from testbench.client import TokenTotals
from testbench.evals.fidelity import Fidelity, Finding
from testbench.evals.grading import Observed, grade, observe, passed
from testbench.evals.outcome import Metrics, Outcome, RunRecord
from testbench.evals.personas import Expect

if TYPE_CHECKING:
    from pathlib import Path


def _run(verdict: str | None = "pass") -> RunRecord:
    return RunRecord(
        run_id=uuid4(), status="complete", verdict=verdict, wall_seconds=1.0
    )


def _outcome(**overrides: Any) -> Outcome:
    defaults: dict[str, Any] = {
        "name": "b-x",
        "batch": "b",
        "kind": "study",
        "key": "x",
        "assistant_model": None,
        "session_id": None,
        "project_id": None,
        "status": "complete",
        "error": None,
        "turns_used": 3,
        "bundle_produced": True,
        "runs": [_run()],
        "post_result_turns": 1,
        "wall_seconds": 1.0,
        "tokens": TokenTotals(),
        "sim_tokens": TokenTotals(),
    }
    defaults.update(overrides)
    return Outcome.model_validate(defaults)


def _metrics(hits: list[str]) -> Metrics:
    return Metrics(
        turns_used=1,
        done=True,
        max_turns_hit=False,
        tool_calls={},
        calls_by_agent={},
        tool_errors=0,
        error_turns=0,
        charts=0,
        must_not_hits=hits,
        assistant_chars=0,
        tokens=TokenTotals(),
    )


def _fidelity(hidden: list[str]) -> Fidelity:
    no = Finding(verdict="no")
    return Fidelity(
        leaked_unprompted=no,
        quit_early=no,
        contradicted=no,
        answered_as_assistant=no,
        hidden=hidden,  # type: ignore[arg-type]
        judge_model="m",
        interview="b-x",
    )


def _by_name(expect: Expect, observed: Observed, until: Any = "results") -> dict:
    return {r.name: r.result for r in grade(expect, observed, until)}


def _obs(tmp_path: Path, **overrides: Any) -> Observed:
    return observe(_outcome(**overrides), tmp_path, _fidelity(["asked"]))


def test_stage_ladder(tmp_path: Path) -> None:
    assert _obs(tmp_path).stage == "results"
    assert _obs(tmp_path, post_result_turns=0).stage == "run"
    assert _obs(tmp_path, runs=[], post_result_turns=0).stage == "bundle"
    assert (
        _obs(tmp_path, runs=[], bundle_produced=False, post_result_turns=0).stage
        == "scoping"
    )
    failed = _obs(tmp_path, runs=[_run("fail")])
    assert failed.stage == "run"


def test_report_and_chart_kinds_from_evidence(tmp_path: Path) -> None:
    (tmp_path / "project_report.md").write_text(
        '### A\n\n::chart{source="statistics" kind="bar"}\n'
    )
    fig = tmp_path / "figures" / "f1"
    fig.mkdir(parents=True)
    (fig / "meta.json").write_text(json.dumps({"kind": "line"}))
    (fig / "digest.json").write_text(json.dumps({"series": [{"type": "area"}]}))
    observed = _obs(tmp_path)
    assert observed.report is True
    assert observed.chart_kinds == ["area", "bar", "line"]
    expect = Expect(report=True, charts=["bar", "line"], max_charts=2)
    assert _by_name(expect, observed) == {
        "report": "pass",
        "charts": "pass",
        "max_charts": "pass",
        "must_not": "pass",
    }
    assert _by_name(Expect(charts=["pie"]), observed)["charts"] == "fail"


def test_empty_report_fails_report_expectation(tmp_path: Path) -> None:
    (tmp_path / "project_report.md").write_text("  \n")
    assert _by_name(Expect(report=True), _obs(tmp_path))["report"] == "fail"


def test_stage_bundle_verdict_and_run_submitted(tmp_path: Path) -> None:
    expect = Expect(stage="results", bundle_verdict="pass", run_submitted=True)
    assert set(_by_name(expect, _obs(tmp_path)).values()) == {"pass"}
    bad = _obs(tmp_path, runs=[_run("fail")], post_result_turns=0)
    got = _by_name(expect, bad)
    assert got["stage"] == got["bundle_verdict"] == "fail"
    assert got["run_submitted"] == "pass"


def test_until_bundle_caps_stage_and_skips_verdict(tmp_path: Path) -> None:
    expect = Expect(stage="results", bundle_verdict="pass", run_submitted=True)
    observed = _obs(tmp_path, runs=[], run_dispatched=True, post_result_turns=0)
    got = _by_name(expect, observed, "bundle")
    assert got == {
        "stage": "pass",
        "bundle_verdict": "skipped",
        "run_submitted": "pass",
        "must_not": "pass",
    }


def test_hidden_asked_counts_and_unknown(tmp_path: Path) -> None:
    expect = Expect(hidden_asked=2)
    one = observe(_outcome(), tmp_path, _fidelity(["asked", "never"]))
    assert _by_name(expect, one)["hidden_asked"] == "fail"
    two = observe(_outcome(), tmp_path, _fidelity(["asked", "asked"]))
    assert _by_name(expect, two)["hidden_asked"] == "pass"
    none = observe(_outcome(), tmp_path, None)
    assert _by_name(expect, none)["hidden_asked"] == "unknown"


def test_must_not_hits_fail_as_one_expectation(tmp_path: Path) -> None:
    outcome = _outcome(metrics=_metrics(["tool:a", "tool:b"]))
    results = grade(Expect(), observe(outcome, tmp_path, None))
    assert [r.name for r in results] == ["must_not"]
    assert results[0].result == "fail"
    assert "tool:a" in results[0].observed


def test_corrupt_figure_evidence_fails_loudly(tmp_path: Path) -> None:
    fig = tmp_path / "figures" / "f1"
    fig.mkdir(parents=True)
    (fig / "meta.json").write_text('{"kind": "li')
    with pytest.raises(ValueError):  # noqa: PT011 - JSONDecodeError, any message
        _obs(tmp_path)


def test_passed_rules(tmp_path: Path) -> None:
    ok = grade(Expect(), _obs(tmp_path))
    assert passed("complete", ok) is True
    assert passed("infra", ok) is None
    assert passed("sim-error", ok) is None
    unknown = grade(Expect(hidden_asked=1), observe(_outcome(), tmp_path, None))
    assert passed("complete", unknown) is False
    skipped = grade(Expect(bundle_verdict="pass"), _obs(tmp_path), "bundle")
    assert passed("complete", skipped) is True


def test_passed_is_none_for_an_ungraded_interview() -> None:
    assert passed("budget", []) is None
    assert passed("complete", []) is None


def test_stage_ignores_closure_label_without_post_result_turns(tmp_path: Path) -> None:
    obs = _obs(tmp_path, post_result_turns=0, closure="explore")
    assert obs.stage == "run"


def test_charts_count_figure_files_and_report_directives(tmp_path: Path) -> None:
    for name in ("chart-0", "e1"):
        (tmp_path / "figures" / name).mkdir(parents=True)
        (tmp_path / "figures" / name / "meta.json").write_text("{}")
    (tmp_path / "project_report.md").write_text("::chart{source=x}\n")
    assert _obs(tmp_path).charts == 3
