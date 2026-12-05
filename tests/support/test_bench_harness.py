"""The benchmark harness: `measure` and `check_budget`, on trivial callables."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from tests.benchmarks import budgets
from tests.support import bench
from tests.support.bench import Timing, check_budget, measure

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _isolated_collector(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bench, "TIMINGS", [])


def _timing(case: str, p95: float) -> Timing:
    return Timing(case=case, n=20, p50=p95 / 2, p95=p95, min=0.0, max=p95)


def test_measure_single_repeat_reports_p95_as_max() -> None:
    timing = measure("t.one", lambda: None, repeat=1)
    assert timing.n == 1
    assert timing.p95 == timing.max == timing.min == timing.p50


def test_measure_p95_is_max_below_twenty_samples() -> None:
    timing = measure("t.few", lambda: None, repeat=5)
    assert timing.n == 5
    assert timing.p95 == timing.max


def test_measure_percentiles_from_twenty_samples() -> None:
    timing = measure("t.many", lambda: None, repeat=20)
    assert timing.min <= timing.p50 <= timing.p95 <= timing.max


def test_measure_runs_warmup_and_setup_outside_the_timing() -> None:
    events: list[str] = []
    measure(
        "t.order",
        lambda: events.append("fn"),
        setup=lambda: events.append("setup"),
        warmup=2,
        repeat=3,
    )
    assert events.count("fn") == 5
    assert events.count("setup") == 5
    assert events[:2] == ["setup", "fn"]


def test_measure_rejects_nonpositive_repeat() -> None:
    with pytest.raises(ValueError, match="repeat"):
        measure("t.bad", lambda: None, repeat=0)


def test_check_budget_records_case_without_budget_and_passes() -> None:
    timing = _timing("t.unbudgeted", 99.0)
    check_budget(timing)
    assert bench.TIMINGS == [timing]


def test_check_budget_fails_over_budget_naming_case_p95_and_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(budgets.BUDGETS, "t.slow", 1.0)
    timing = _timing("t.slow", 2.5)
    with pytest.raises(pytest.fail.Exception, match=r"t\.slow.*2\.5.*1\.0"):
        check_budget(timing)
    assert bench.TIMINGS == [timing]


def test_check_budget_passes_within_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(budgets.BUDGETS, "t.fast", 1.0)
    check_budget(_timing("t.fast", 0.5))


def test_results_file_holds_every_case(tmp_path: Path) -> None:
    check_budget(_timing("t.a", 0.1))
    check_budget(_timing("t.b", 0.2))
    out = tmp_path / "results.json"
    bench.write_results(out)
    data = json.loads(out.read_text())
    assert [t["case"] for t in data["timings"]] == ["t.a", "t.b"]
    assert {"platform", "cpu_count", "pypsa", "datarecord"} <= data.keys()


def test_results_file_merges_earlier_sessions(tmp_path: Path) -> None:
    out = tmp_path / "results.json"
    check_budget(_timing("t.a", 0.1))
    check_budget(_timing("t.b", 0.2))
    bench.write_results(out)
    bench.TIMINGS.clear()
    check_budget(_timing("t.b", 0.3))
    check_budget(_timing("t.c", 0.4))
    bench.write_results(out)
    data = json.loads(out.read_text())
    assert [(t["case"], t["p95"]) for t in data["timings"]] == [
        ("t.a", 0.1),
        ("t.b", 0.3),
        ("t.c", 0.4),
    ]


def test_results_file_serialises_peak_rss_when_set(tmp_path: Path) -> None:
    check_budget(replace(_timing("t.rss", 0.1), peak_rss_mb=512.5))
    check_budget(_timing("t.plain", 0.1))
    out = tmp_path / "results.json"
    bench.write_results(out)
    by_case = {t["case"]: t for t in json.loads(out.read_text())["timings"]}
    assert by_case["t.rss"]["peak_rss_mb"] == 512.5
    assert by_case["t.plain"]["peak_rss_mb"] is None
