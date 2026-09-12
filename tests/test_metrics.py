"""The /metrics endpoint, everything recomputed from the DB and ReconcileHealth
per scrape, never an in-process counter.

HTTP seam over build()/build_authenticated(), same as test_health.py.
app.state.metrics_registry is normally stashed by the lifespan. These tests
assign it directly with build_registry() instead of running the full
lifespan, which would try to reach the fake postgres/redis
build_authenticated() points at.
"""

import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.database import new_session
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
    User,
    UserRole,
    UserStatus,
    utcnow,
)
from pypsa_app.backend.observability import metrics as metrics_module
from pypsa_app.backend.observability.metrics import RUN_DURATION_BUCKETS, build_registry
from pypsa_app.backend.services.run_reconcile import ReconcileHealth
from tests.test_app_wiring import build, build_authenticated


def _samples(body: str) -> dict[tuple[str, tuple[tuple[str, str], ...]], float]:
    """Every exposed sample, keyed by (name, sorted label pairs)."""
    result: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
    for family in text_string_to_metric_families(body):
        for sample in family.samples:
            result[(sample.name, tuple(sorted(sample.labels.items())))] = sample.value
    return result


def _add_user(session: Session) -> User:
    user = User(
        username=f"u-{uuid.uuid4().hex[:8]}",
        role=UserRole.MEMBER,
        status=UserStatus.ACTIVE,
    )
    session.add(user)
    session.commit()
    return user


def _add_run(
    session: Session,
    owner: User,
    *,
    status: RunStatus = RunStatus.QUEUED,
    created_at: datetime | None = None,
    started_at: datetime | None = None,
    completed_at: datetime | None = None,
) -> Run:
    extra: dict[str, Any] = {}
    if created_at is not None:
        extra["created_at"] = created_at
    project = Project(user_id=owner.id, name="p")
    session.add(project)
    session.flush()
    run = Run(
        id=uuid.uuid4(),
        user_id=owner.id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=status,
        started_at=started_at,
        completed_at=completed_at,
        **extra,
    )
    session.add(run)
    session.commit()
    return run


@pytest.fixture
def health() -> ReconcileHealth:
    return ReconcileHealth()


@pytest.fixture
def app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, health: ReconcileHealth
) -> FastAPI:
    """The local-mode app shape, with metrics_registry stashed as the lifespan
    would, and a freshly migrated private sqlite database."""
    monkeypatch.setattr(
        settings_module.settings, "database_url", f"sqlite:///{tmp_path}/metrics.db"
    )
    run_migrations()
    instance = build()
    instance.state.metrics_registry = build_registry(health)
    return instance


def test_empty_database_renders_zero_gauges(app: FastAPI) -> None:
    response = TestClient(app).get("/metrics")

    assert response.status_code == 200
    samples = _samples(response.text)
    assert samples[("pypsa_app_runs_queued", ())] == 0.0
    assert samples[("pypsa_app_run_oldest_queued_seconds", ())] == 0.0


def test_queued_and_running_gauges(app: FastAPI) -> None:
    with new_session() as session:
        owner = _add_user(session)
        _add_run(
            session,
            owner,
            status=RunStatus.QUEUED,
            created_at=utcnow() - timedelta(seconds=30),
        )
        _add_run(
            session,
            owner,
            status=RunStatus.QUEUED,
            created_at=utcnow() - timedelta(seconds=10),
        )
        _add_run(session, owner, status=RunStatus.RUNNING)

    samples = _samples(TestClient(app).get("/metrics").text)

    assert samples[("pypsa_app_runs_queued", ())] == 2.0
    assert samples[("pypsa_app_runs_running", ())] == 1.0
    assert samples[("pypsa_app_run_oldest_queued_seconds", ())] > 0.0


def test_reconcile_counters_mirror_health(
    app: FastAPI, health: ReconcileHealth
) -> None:
    health.total_failures = 7
    health.consecutive_failures = 3
    health.passes = 12

    samples = _samples(TestClient(app).get("/metrics").text)

    assert samples[("pypsa_app_reconcile_failures_total", ())] == 7.0
    assert samples[("pypsa_app_reconcile_consecutive_failures", ())] == 3.0
    assert samples[("pypsa_app_reconcile_passes_total", ())] == 12.0


def test_completed_run_lands_in_the_right_duration_bucket(app: FastAPI) -> None:
    with new_session() as session:
        owner = _add_user(session)
        started = utcnow() - timedelta(seconds=400)
        _add_run(
            session,
            owner,
            status=RunStatus.COMPLETED,
            started_at=started,
            completed_at=utcnow(),
        )

    samples = _samples(TestClient(app).get("/metrics").text)

    def bucket(le: str) -> float:
        return samples[
            (
                "pypsa_app_run_duration_seconds_bucket",
                (("le", le), ("status", "completed")),
            )
        ]

    assert bucket("300") == 0.0
    assert bucket("900") == 1.0
    assert bucket("+Inf") == 1.0


def test_run_past_the_top_bucket_still_emits_its_series(app: FastAPI) -> None:
    """A run longer than every finite bucket must not vanish from the histogram.
    All finite buckets stay 0, but +Inf, _count and _sum are still emitted."""
    duration_seconds = 90000
    with new_session() as session:
        owner = _add_user(session)
        started = utcnow() - timedelta(seconds=duration_seconds)
        _add_run(
            session,
            owner,
            status=RunStatus.FAILED,
            started_at=started,
            completed_at=utcnow(),
        )

    samples = _samples(TestClient(app).get("/metrics").text)

    for bound in RUN_DURATION_BUCKETS:
        assert (
            samples[
                (
                    "pypsa_app_run_duration_seconds_bucket",
                    (("le", str(bound)), ("status", "failed")),
                )
            ]
            == 0.0
        )
    assert (
        samples[
            (
                "pypsa_app_run_duration_seconds_bucket",
                (("le", "+Inf"), ("status", "failed")),
            )
        ]
        == 1.0
    )
    assert (
        samples[("pypsa_app_run_duration_seconds_count", (("status", "failed"),))]
        == 1.0
    )
    sum_value = samples[("pypsa_app_run_duration_seconds_sum", (("status", "failed"),))]
    assert abs(sum_value - duration_seconds) < 1.0


def test_database_failure_still_returns_reconcile_metrics(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _raise_new_session() -> Any:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(metrics_module, "new_session", _raise_new_session)

    response = TestClient(app).get("/metrics")

    assert response.status_code == 200
    samples = _samples(response.text)
    assert ("pypsa_app_reconcile_failures_total", ()) in samples
    assert ("pypsa_app_runs_queued", ()) not in samples


def test_metrics_served_in_both_shapes_and_hidden_from_openapi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        settings_module.settings, "database_url", f"sqlite:///{tmp_path}/metrics.db"
    )
    run_migrations()

    for factory in (build, build_authenticated):
        instance = factory()
        instance.state.metrics_registry = build_registry(ReconcileHealth())

        response = TestClient(instance).get("/metrics")

        assert response.status_code == 200
        assert "/metrics" not in instance.openapi()["paths"]
