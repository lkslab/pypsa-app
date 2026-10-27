"""Fetches queue as project-less `sync_datasets` tasks, one per version."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import TaskStatus
from pypsa_app.backend.services.datasets import queue
from pypsa_app.backend.services.datasets.queue import (
    fetching_versions,
    queue_dataset_sync,
    queue_missing,
)
from pypsa_app.backend.services.datasets.versions import parse_defaults
from pypsa_app.backend.tasks import short_tasks
from tests.helpers.datasets import CONFIG_YAML, PIN, VERSIONS_CSV, write_dataset

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

DEFAULTS = parse_defaults(PIN, VERSIONS_CSV, CONFIG_YAML)


@pytest.fixture
def app(app_factory):  # type: ignore[no-untyped-def]
    return app_factory()


@pytest.fixture(autouse=True)
def _no_backends(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(queue, "_has_backend", lambda: False)


def test_a_fetch_belongs_to_no_project_and_is_queued_once(app, db: Session) -> None:  # type: ignore[no-untyped-def]
    first = queue_dataset_sync(db, [("osm", "0.7")])
    again = queue_dataset_sync(db, [("osm", "0.7")])
    assert len(first) == 1
    assert [t.id for t in again] == [first[0].id]
    task = first[0]
    assert task.kind == "sync_datasets"
    assert task.project_id is None
    assert task.payload == {"datasets": [{"name": "osm", "version": "0.7"}]}
    assert fetching_versions(db) == {("osm", "0.7")}


def test_a_failed_fetch_waits_before_it_is_queued_again(app, db: Session) -> None:  # type: ignore[no-untyped-def]
    (task,) = queue_dataset_sync(db, [("corine", "v18_5")])
    task.status = TaskStatus.FAILED
    task.finished_at = datetime.now(UTC)
    db.commit()
    assert queue_dataset_sync(db, [("corine", "v18_5")]) == []
    task.finished_at = datetime.now(UTC) - timedelta(minutes=11)
    db.commit()
    (retry,) = queue_dataset_sync(db, [("corine", "v18_5")])
    assert retry.id != task.id
    assert retry.idempotency_key.startswith(task.idempotency_key)


def test_queue_missing_skips_present_and_synthetic_without_a_backend(
    app, db: Session
) -> None:  # type: ignore[no-untyped-def]
    write_dataset("powerplants", "0.8.1")
    tasks = queue_missing(db, defaults=DEFAULTS)
    names = {e["name"] for t in tasks for e in t.payload["datasets"]}
    assert names == {"osm", "corine", "population_count", "costs"}


def test_queue_missing_takes_the_synthetic_one_with_a_backend(
    app,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,  # type: ignore[no-untyped-def]
) -> None:
    monkeypatch.setattr(queue, "_has_backend", lambda: True)
    tasks = queue_missing(db, ["cell_capacity_factor"], defaults=DEFAULTS)
    assert tasks[0].payload["datasets"] == [
        {"name": "cell_capacity_factor", "version": "europe-2013-sarah3-era5"}
    ]


def test_the_task_body_fetches_each_version(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, str | None]] = []

    class _Manifest:
        def __init__(self, name: str, version: str | None) -> None:
            self.dataset = name
            self.version = version or "v"
            self.origin = "archive"
            self.files: list[object] = []

    def fake_fetch(name: str, version: str | None = None) -> _Manifest:
        asked.append((name, version))
        return _Manifest(name, version)

    monkeypatch.setattr(short_tasks, "fetch_dataset", fake_fetch)
    result = short_tasks.TASK_BODIES["sync_datasets"](
        {"datasets": [{"name": "osm", "version": "0.7"}]}
    )
    assert asked == [("osm", "0.7")]
    assert result == {"osm": {"version": "0.7", "origin": "archive", "bytes": 0}}
