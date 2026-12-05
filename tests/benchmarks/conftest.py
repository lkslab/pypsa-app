"""Fixtures and reporting for the read-path benchmarks."""

from __future__ import annotations

from pathlib import Path

import pytest

from pypsa_app.backend.workdir.record import load_source_network
from tests.benchmarks.budgets import BUDGETS
from tests.recordstats.networks import write_record_dir
from tests.support import bench
from tests.support.scale_network import scale_record_fixture
from tests.support.worlds import redis_url

__all__ = ["redis_url"]

SMALL_SOURCE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "networks" / "eur_mini.nc"
)


@pytest.fixture(scope="session")
def scale_record_path(request: pytest.FixtureRequest) -> Path:
    """The full-year hourly record, built into pytest's cache on first use."""
    return scale_record_fixture(request)


@pytest.fixture(scope="session")
def small_record_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """`eur_mini.nc` written as a record into a session temp dir."""
    network, _ = load_source_network(SMALL_SOURCE)
    dest = tmp_path_factory.mktemp("bench-small") / "record"
    write_record_dir(network, dest)
    return dest


@pytest.fixture(params=["scale", "small"])
def record_case(request: pytest.FixtureRequest) -> tuple[str, Path]:
    """`(scale, record path)` for each record size."""
    return request.param, request.getfixturevalue(f"{request.param}_record_path")


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter, config: pytest.Config
) -> None:
    """One row per benchmark case: case, n, p50, p95, budget."""
    del config
    if not bench.TIMINGS:
        return
    terminalreporter.section("benchmarks")
    width = max(len(t.case) for t in bench.TIMINGS)
    terminalreporter.write_line(
        f"{'case':<{width}}  {'n':>3}  {'p50 s':>9}  {'p95 s':>9}  {'budget s':>9}"
    )
    for t in bench.TIMINGS:
        budget = BUDGETS.get(t.case)
        shown = "-" if budget is None else f"{budget:.3f}"
        terminalreporter.write_line(
            f"{t.case:<{width}}  {t.n:>3}  {t.p50:>9.4f}  {t.p95:>9.4f}  {shown:>9}"
        )


def pytest_sessionfinish(session: pytest.Session) -> None:
    """Merge the session's timings into `.pytest_cache/d/benchmarks/results.json`."""
    cache = session.config.cache
    if cache is None or not bench.TIMINGS:
        return
    bench.write_results(cache.mkdir("benchmarks") / "results.json")
