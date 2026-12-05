"""`convert_to_record` wall time and peak RSS, each run in a fresh spawned child.

The child's own `ru_maxrss` is the peak, so the parent's memory does not skew it.
"""

from __future__ import annotations

import multiprocessing
import os
import resource
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.workdir.record import convert_to_record
from tests.support.bench import Timing, check_budget
from tests.support.scale_network import build_scale_network

if TYPE_CHECKING:
    from multiprocessing.connection import Connection

pytestmark = pytest.mark.benchmark

NETWORK_ENV = "PYPSA_APP_BENCH_NETWORK"
_BYTES_PER_MB = 1024 * 1024
_KIB_PER_MB = 1024


def _peak_rss_mb() -> float:
    """This process's peak RSS in MB: `ru_maxrss` is bytes on macOS, KiB elsewhere."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (_BYTES_PER_MB if sys.platform == "darwin" else _KIB_PER_MB)


def _convert_child(source: Path, work: Path, conn: Connection) -> None:
    """Convert `source`, then send `("ok", seconds, peak_mb)` or `("refused", msg)`."""
    try:
        started = time.perf_counter()
        convert_to_record(
            source,
            work / "bench.record",
            staging_root=work / "staging",
            origin="converted",
            source_path=None,
            run_id=None,
            display_name=source.name,
            replace=True,
            currency=None,
        )
        elapsed = time.perf_counter() - started
        conn.send(("ok", elapsed, _peak_rss_mb()))
    except UnprocessableError as exc:
        conn.send(("refused", exc.detail))
    finally:
        conn.close()


def _run_convert(source: Path, work: Path) -> Timing:
    """Convert `source` in a spawned child and build the case's `Timing`."""
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_convert_child, args=(source, work, child))
    proc.start()
    child.close()
    try:
        message = parent.recv()
    except EOFError:
        proc.join()
        pytest.fail(f"convert child died with exit code {proc.exitcode}", pytrace=False)
    proc.join()
    if message[0] == "refused":
        pytest.fail(f"convert refused the network: {message[1]}", pytrace=False)
    _, elapsed, peak = message
    return Timing(
        case=f"convert.nc.{source.stem}",
        n=1,
        p50=elapsed,
        p95=elapsed,
        min=elapsed,
        max=elapsed,
        peak_rss_mb=peak,
    )


def test_convert_scale(tmp_path: Path) -> None:
    source = tmp_path / "scale.nc"
    build_scale_network().export_to_netcdf(source)
    check_budget(_run_convert(source, tmp_path))


def test_convert_env_network(tmp_path: Path) -> None:
    named = os.environ.get(NETWORK_ENV)
    if not named:
        pytest.skip(f"{NETWORK_ENV} is not set")
    check_budget(_run_convert(Path(named), tmp_path))
