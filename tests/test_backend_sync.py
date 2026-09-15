"""Startup backend-sync: the DB half (`sync_backends`/`sync_local_backend`)
and the registry it feeds (`BackendRegistry.load`), plus the startup health
probe (`probe_backends`) that runs over it.

The lifespan assertion (a real `create_app` run populating
`app.state.backend_registry`) lives in `test_run_reconcile.py`, extending its
existing lifespan test.
"""

import logging
import uuid

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import SnakedispatchBackend
from pypsa_app.backend.services import backend_registry as backend_registry_module
from pypsa_app.backend.services.backend_registry import (
    LOCAL_BACKEND_NAME,
    LOCAL_BACKEND_URL,
    BackendRegistry,
    probe_backends,
    sync_backends,
    sync_local_backend,
)
from pypsa_app.backend.services.compute import ComputeBackend
from snakedispatch.models import HealthResponse
from tests.helpers.compute import FakeComputeBackend


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


def add_backend(
    db: Session, name: str, url: str, *, is_active: bool = True
) -> SnakedispatchBackend:
    backend = SnakedispatchBackend(name=name, url=url, is_active=is_active)
    db.add(backend)
    db.commit()
    return backend


# --- sync_backends -----------------------------------------------------------


def test_sync_backends_inserts_configured_backends(app: FastAPI, db: Session) -> None:
    rows = sync_backends(db, {"one": "http://one.invalid"})

    assert [r.name for r in rows] == ["one"]
    assert rows[0].url == "http://one.invalid"
    assert rows[0].is_active is True


def test_sync_backends_deactivates_a_row_no_longer_configured(
    app: FastAPI, db: Session
) -> None:
    add_backend(db, "stale", "http://stale.invalid")

    rows = sync_backends(db, {"fresh": "http://fresh.invalid"})

    by_name = {r.name: r for r in rows}
    assert by_name["stale"].is_active is False
    assert by_name["fresh"].is_active is True


def test_sync_backends_updates_a_changed_url(app: FastAPI, db: Session) -> None:
    add_backend(db, "one", "http://old.invalid")

    rows = sync_backends(db, {"one": "http://new.invalid"})

    assert [r.name for r in rows] == ["one"]
    assert rows[0].url == "http://new.invalid"
    assert rows[0].is_active is True


def test_sync_backends_commits(app: FastAPI, db: Session) -> None:
    sync_backends(db, {"one": "http://one.invalid"})

    with_fresh_read = db.scalars(select(SnakedispatchBackend)).all()
    assert [r.name for r in with_fresh_read] == ["one"]


# --- sync_local_backend --------------------------------------------------------


def test_sync_local_backend_creates_the_sentinel_once(
    app: FastAPI, db: Session
) -> None:
    first = sync_local_backend(db)
    second = sync_local_backend(db)

    assert first.id == second.id
    assert first.name == LOCAL_BACKEND_NAME
    assert first.url == LOCAL_BACKEND_URL
    rows = db.scalars(select(SnakedispatchBackend)).all()
    assert len(rows) == 1


def test_sync_local_backend_deactivates_other_rows(app: FastAPI, db: Session) -> None:
    other = add_backend(db, "hpc", "http://hpc.invalid")

    local = sync_local_backend(db)

    db.refresh(other)
    assert other.is_active is False
    assert local.is_active is True
    assert local.name == LOCAL_BACKEND_NAME


# --- BackendRegistry.load -------------------------------------------------------


def test_load_registers_only_active_rows(app: FastAPI, db: Session) -> None:
    active = add_backend(db, "active", "http://active.invalid", is_active=True)
    inactive = add_backend(db, "inactive", "http://inactive.invalid", is_active=False)
    registry = BackendRegistry()

    registry.load([active, inactive])

    assert registry.get_backend(active.id) is not None
    assert registry.get_name(active.id) == "active"
    assert registry.get_backend(inactive.id) is None
    assert registry.get_name(inactive.id) is None


def test_load_drops_previous_entries(app: FastAPI, db: Session) -> None:
    first = add_backend(db, "first", "http://first.invalid")
    second = add_backend(db, "second", "http://second.invalid")
    registry = BackendRegistry()
    registry.load([first])
    assert registry.get_backend(first.id) is not None

    registry.load([second])

    assert registry.get_backend(first.id) is None
    assert registry.get_name(first.id) is None
    assert registry.get_backend(second.id) is not None


def test_load_on_an_unrelated_backend_id_is_a_noop() -> None:
    registry = BackendRegistry()

    registry.load([])

    assert registry.get_backend(uuid.uuid4()) is None


# --- probe_backends ------------------------------------------------------------


def _registry_with(
    monkeypatch: pytest.MonkeyPatch, backend: ComputeBackend, name: str = "stub"
) -> BackendRegistry:
    monkeypatch.setattr(
        backend_registry_module, "compute_backend_for", lambda _row: backend
    )
    registry = BackendRegistry()
    registry.register(uuid.uuid4(), name, "http://stub.invalid")
    return registry


def test_probe_backends_logs_the_reported_runtime(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    health = HealthResponse(status="ok", transport=True, runtime="unsafe-process")
    registry = _registry_with(
        monkeypatch, FakeComputeBackend(health_response=health), name="stub"
    )

    with caplog.at_level(logging.INFO, logger=backend_registry_module.__name__):
        probe_backends(registry)

    assert "stub" in caplog.text
    assert "unsafe-process" in caplog.text


def test_probe_backends_does_not_raise_when_backend_returns_none(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    registry = _registry_with(
        monkeypatch, FakeComputeBackend(health_response=None), name="stub"
    )

    with caplog.at_level(logging.WARNING, logger=backend_registry_module.__name__):
        probe_backends(registry)

    assert "unreachable" in caplog.text


def test_probe_backends_warns_on_degraded_status(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    health = HealthResponse(status="degraded", transport=True, runtime="unsafe-process")
    registry = _registry_with(
        monkeypatch, FakeComputeBackend(health_response=health), name="stub"
    )

    with caplog.at_level(logging.WARNING, logger=backend_registry_module.__name__):
        probe_backends(registry)

    assert "degraded" in caplog.text
    assert "stub" in caplog.text


def test_probe_backends_warns_on_microvm_runtime_without_image_digest(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    health = HealthResponse(
        status="ok", transport=True, runtime="microvm", image_digest=None
    )
    registry = _registry_with(
        monkeypatch, FakeComputeBackend(health_response=health), name="stub"
    )

    with caplog.at_level(logging.WARNING, logger=backend_registry_module.__name__):
        probe_backends(registry)

    assert "microvm" in caplog.text
    assert "stub" in caplog.text
