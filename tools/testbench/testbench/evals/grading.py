"""Grade an interview against its persona's `expect` block. Pure.

`observe` reads the evidence the interview saved from the app's API;
`grade` compares it with the expectations and says pass, fail, skipped
(unreachable under `--until bundle`) or unknown (no data to tell).
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from testbench.evals.outcome import ExpectationResult

if TYPE_CHECKING:
    from pathlib import Path

    from testbench.evals.fidelity import Fidelity
    from testbench.evals.interview import Until
    from testbench.evals.outcome import Outcome
    from testbench.evals.personas import Expect

Stage = Literal["scoping", "bundle", "run", "results"]
_STAGES: tuple[Stage, ...] = ("scoping", "bundle", "run", "results")
_CHART_DIRECTIVE = re.compile(r"^\s*::chart\{(.*)\}\s*$", re.M)
_KIND_ATTR = re.compile(r"""\bkind\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'}]+))""")


class Observed(BaseModel):
    """What the interview's evidence shows."""

    stage: Stage
    report: bool
    chart_kinds: list[str] = Field(default_factory=list)
    charts: int = 0
    bundle_verdict: str | None = None
    run_submitted: bool
    # None when no fidelity verdict exists.
    hidden_asked: int | None = None
    must_not_hits: list[str] = Field(default_factory=list)


def _stage(outcome: Outcome) -> Stage:
    last = outcome.runs[-1] if outcome.runs else None
    reached = outcome.post_result_turns > 0
    if last is not None and last.verdict == "pass" and reached:
        return "results"
    if outcome.runs or outcome.run_dispatched:
        return "run"
    return "bundle" if outcome.bundle_produced else "scoping"


def _load(path: Path) -> dict[str, object]:
    data = json.loads(path.read_text())
    return data if isinstance(data, dict) else {}


def _kinds(interview_dir: Path, report: str) -> list[str]:
    kinds: set[str] = set()
    for meta_path in interview_dir.glob("figures/*/meta.json"):
        meta = _load(meta_path)
        kinds.update(
            str(meta[key]) for key in ("kind", "form") if isinstance(meta.get(key), str)
        )
    for digest_path in interview_dir.glob("figures/*/digest.json"):
        series = _load(digest_path).get("series")
        if isinstance(series, list):
            kinds.update(
                str(entry["type"])
                for entry in series
                if isinstance(entry, dict) and entry.get("type")
            )
    for attrs in _CHART_DIRECTIVE.findall(report):
        match = _KIND_ATTR.search(attrs)
        if match:
            kinds.add(next(group for group in match.groups() if group is not None))
    return sorted(kinds)


def observe(
    outcome: Outcome, interview_dir: Path, fidelity: Fidelity | None
) -> Observed:
    """Read the evidence the interview fetched from the API."""
    report_path = interview_dir / "project_report.md"
    report = report_path.read_text() if report_path.is_file() else ""
    return Observed(
        stage=_stage(outcome),
        report=bool(report.strip()),
        chart_kinds=_kinds(interview_dir, report),
        charts=len(_CHART_DIRECTIVE.findall(report))
        + len(list(interview_dir.glob("figures/*/meta.json"))),
        bundle_verdict=outcome.runs[-1].verdict if outcome.runs else None,
        run_submitted=bool(outcome.runs) or outcome.run_dispatched,
        hidden_asked=(None if fidelity is None else fidelity.hidden.count("asked")),
        must_not_hits=list(outcome.metrics.must_not_hits) if outcome.metrics else [],
    )


def _result(
    name: str,
    expected: object,
    observed: object,
    ok: bool | None,  # noqa: FBT001
) -> ExpectationResult:
    return ExpectationResult(
        name=name,
        expected=str(expected),
        observed=str(observed),
        result="unknown" if ok is None else ("pass" if ok else "fail"),
    )


def _skipped(name: str, expected: object, observed: object) -> ExpectationResult:
    return ExpectationResult(
        name=name, expected=str(expected), observed=str(observed), result="skipped"
    )


def grade(
    expect: Expect, observed: Observed, until: Until = "results"
) -> list[ExpectationResult]:
    """One result per expectation that is set, plus `must_not` always."""
    results: list[ExpectationResult] = []
    if expect.stage is not None:
        # `--until bundle` stops once the run is dispatched, so `results`
        # is not reachable: the bar is capped at `run`.
        wanted = expect.stage
        if until == "bundle" and _STAGES.index(wanted) > _STAGES.index("run"):
            wanted = "run"
        ok = _STAGES.index(observed.stage) >= _STAGES.index(wanted)
        results.append(_result("stage", wanted, observed.stage, ok))
    if expect.report is not None:
        results.append(
            _result(
                "report",
                expect.report,
                observed.report,
                expect.report == observed.report,
            )
        )
    if expect.charts:
        missing = [kind for kind in expect.charts if kind not in observed.chart_kinds]
        results.append(
            _result(
                "charts",
                ",".join(expect.charts),
                ",".join(observed.chart_kinds) or "none",
                not missing,
            )
        )
    if expect.max_charts is not None:
        results.append(
            _result(
                "max_charts",
                f"<= {expect.max_charts}",
                observed.charts,
                observed.charts <= expect.max_charts,
            )
        )
    if expect.bundle_verdict is not None:
        if until == "bundle":
            results.append(
                _skipped(
                    "bundle_verdict", expect.bundle_verdict, observed.bundle_verdict
                )
            )
        else:
            results.append(
                _result(
                    "bundle_verdict",
                    expect.bundle_verdict,
                    observed.bundle_verdict,
                    expect.bundle_verdict == observed.bundle_verdict,
                )
            )
    if expect.run_submitted is not None:
        results.append(
            _result(
                "run_submitted",
                expect.run_submitted,
                observed.run_submitted,
                expect.run_submitted == observed.run_submitted,
            )
        )
    if expect.hidden_asked is not None:
        asked_ok = (
            None
            if observed.hidden_asked is None
            else observed.hidden_asked >= expect.hidden_asked
        )
        results.append(
            _result(
                "hidden_asked",
                f">= {expect.hidden_asked}",
                "no fidelity verdict"
                if observed.hidden_asked is None
                else observed.hidden_asked,
                asked_ok,
            )
        )
    results.append(
        _result(
            "must_not",
            "no hits",
            ", ".join(observed.must_not_hits) or "none",
            not observed.must_not_hits,
        )
    )
    return results


def passed(status: str, results: list[ExpectationResult]) -> bool | None:
    """None for `infra`/`sim-error` or an ungraded interview.

    Else True when nothing failed or is unknown. A graded interview always
    carries the `must_not` result, so no results means it was never graded
    (skipped by the core-hour cap, or no turns)."""
    if status in ("infra", "sim-error") or not results:
        return None
    return all(result.result in ("pass", "skipped") for result in results)
