"""Prometheus /metrics, everything computed from the DB and TickHealth
per scrape, mirroring health.py's stance that nothing here is in-process
state. A server-mode run finishes in the worker process, so counting runs
in the API process would just be wrong.
"""

import logging
from collections import defaultdict
from collections.abc import Iterator, Sequence
from datetime import datetime

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest
from prometheus_client.core import (
    CounterMetricFamily,
    GaugeMetricFamily,
    HistogramMetricFamily,
    Metric,
)
from prometheus_client.registry import Collector
from sqlalchemy import Row, func, select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Run, RunStatus, utcnow
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.tasks.tick import TickHealth

logger = logging.getLogger(__name__)

RUN_DURATION_BUCKETS = (60, 300, 900, 1800, 3600, 7200, 14400, 43200, 86400)


class RunCollector(Collector):
    """One Collector holding every metric, recomputed fresh on each collect().

    Reconcile metrics come straight from the shared ``TickHealth`` object
    (``pypsa_app_reconcile_*`` names stay, the external telemetry contract).
    Run metrics need the database, so a failure there is fault isolation
    rather than a failed scrape.
    """

    def __init__(self, health: TickHealth) -> None:
        self._health = health

    def collect(self) -> Iterator[Metric]:
        yield from self._reconcile_metrics()
        yield from self._run_metrics()

    def _reconcile_metrics(self) -> Iterator[Metric]:
        failures = CounterMetricFamily(
            "pypsa_app_reconcile_failures_total",
            "Total reconcile loop failures since process start.",
        )
        failures.add_metric([], self._health.total_failures)
        yield failures

        consecutive = GaugeMetricFamily(
            "pypsa_app_reconcile_consecutive_failures",
            "Consecutive reconcile loop failures right now.",
        )
        consecutive.add_metric([], self._health.consecutive_failures)
        yield consecutive

        passes = CounterMetricFamily(
            "pypsa_app_reconcile_passes_total",
            "Total successful reconcile loop passes.",
        )
        passes.add_metric([], self._health.passes)
        yield passes

    def _run_metrics(self) -> Iterator[Metric]:
        try:
            queued, running, oldest_queued_seconds, duration_rows = self._query()
        except Exception:
            logger.warning(
                "Metrics scrape could not read the runs table", exc_info=True
            )
            return

        queued_gauge = GaugeMetricFamily(
            "pypsa_app_runs_queued", "Runs currently queued."
        )
        queued_gauge.add_metric([], queued)
        yield queued_gauge

        running_gauge = GaugeMetricFamily(
            "pypsa_app_runs_running", "Runs currently running."
        )
        running_gauge.add_metric([], running)
        yield running_gauge

        oldest_gauge = GaugeMetricFamily(
            "pypsa_app_run_oldest_queued_seconds",
            "Age in seconds of the oldest queued run, 0 when nothing is queued.",
        )
        oldest_gauge.add_metric([], oldest_queued_seconds)
        yield oldest_gauge

        yield self._duration_histogram(duration_rows)

    @staticmethod
    def _query() -> tuple[
        int,
        int,
        float,
        Sequence[Row[tuple[RunStatus, datetime | None, datetime | None]]],
    ]:
        with new_session() as db:
            queued, running, oldest_queued_at = db.execute(
                select(
                    func.count().filter(Run.status == RunStatus.QUEUED),
                    func.count().filter(Run.status == RunStatus.RUNNING),
                    func.min(Run.created_at).filter(Run.status == RunStatus.QUEUED),
                )
            ).one()
            oldest_queued_seconds = (
                (utcnow() - oldest_queued_at).total_seconds()
                if oldest_queued_at is not None
                else 0.0
            )

            # ponytail: full scan of terminal runs per scrape, move to a SQL
            # bucket query past ~100k runs
            duration_rows = db.execute(
                select(Run.status, Run.started_at, Run.completed_at).where(
                    Run.status.in_(TERMINAL_STATUSES),
                    Run.started_at.isnot(None),
                    Run.completed_at.isnot(None),
                )
            ).all()
        return queued, running, oldest_queued_seconds, duration_rows

    @staticmethod
    def _duration_histogram(
        rows: Sequence[Row[tuple[RunStatus, datetime | None, datetime | None]]],
    ) -> HistogramMetricFamily:
        histogram = HistogramMetricFamily(
            "pypsa_app_run_duration_seconds",
            "Duration in seconds of terminal runs, by status.",
            labels=["status"],
        )
        bucket_counts: dict[str, list[int]] = defaultdict(
            lambda: [0] * len(RUN_DURATION_BUCKETS)
        )
        sums: dict[str, float] = defaultdict(float)
        counts: dict[str, int] = defaultdict(int)
        for status, started_at, completed_at in rows:
            # The query's own WHERE clause already excludes nulls, this check
            # only satisfies the columns' nullable type.
            if started_at is None or completed_at is None:
                continue
            label = status.value.lower()
            duration = (completed_at - started_at).total_seconds()
            sums[label] += duration
            counts[label] += 1
            for i, bound in enumerate(RUN_DURATION_BUCKETS):
                if duration <= bound:
                    bucket_counts[label][i] += 1

        for label in sorted(counts):
            buckets = [
                (str(bound), float(count))
                for bound, count in zip(
                    RUN_DURATION_BUCKETS, bucket_counts[label], strict=True
                )
            ]
            buckets.append(("+Inf", float(counts[label])))
            histogram.add_metric([label], buckets=buckets, sum_value=sums[label])
        return histogram


def build_registry(health: TickHealth) -> CollectorRegistry:
    """A fresh registry holding only RunCollector, never the process-global
    default registry (which prometheus_client and its dependencies also
    register process/platform collectors onto)."""
    registry = CollectorRegistry()
    registry.register(RunCollector(health))
    return registry


def render(registry: CollectorRegistry) -> tuple[bytes, str]:
    return generate_latest(registry), CONTENT_TYPE_LATEST


__all__ = ["RUN_DURATION_BUCKETS", "RunCollector", "build_registry", "render"]
