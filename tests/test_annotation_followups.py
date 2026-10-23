"""The sector classification is queued the moment a record finishes converting,
without the listing having to come by first."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.kernel.record import record_version
from pypsa_app.backend.kernel.workdir import project_dir, stage_upload
from pypsa_app.backend.models import Task, TaskStatus, User
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.networks import store
from pypsa_app.backend.tasks import annotations as annotations_task
from tests.helpers.git import mark_checkout
from tests.helpers.networks import sited_network
from tests.helpers.users import add_project

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


@pytest.fixture
def app(app_factory):  # type: ignore[no-untyped-def]
    return app_factory()


@pytest.fixture
def project(app, db: Session) -> Project:  # type: ignore[no-untyped-def]
    system = db.scalar(select(User).where(User.username == "system"))
    assert system is not None
    project = add_project(db, system)
    mark_checkout(project_dir(project))
    return project


def _configure_decision_model(db: Session) -> None:
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-x")
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_MODEL, "jev-1")


def _write_source(root: Path, rel: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    sited_network().export_to_netcdf(path)
    return path


def _tasks(db: Session) -> list[Task]:
    db.expire_all()
    return list(db.scalars(select(Task)).all())


def test_a_converted_source_queues_its_classification(
    project: Project, db: Session
) -> None:
    _configure_decision_model(db)
    _write_source(project_dir(project), "results/study.nc")

    store.convert_project_source(project, "results/study.nc")

    (task,) = _tasks(db)
    assert task.kind == "annotate"
    assert task.status is TaskStatus.QUEUED
    assert task.payload == {
        "project_id": str(project.id),
        "path": "results/study.record",
    }
    version = record_version(project_dir(project) / "results/study.record")
    assert task.idempotency_key == annotations_task.annotate_key(
        project.id, "results/study.record", version
    )
    # the listing's catch-up finds nothing left to queue
    entries = store.scan_project_networks(project, live=False).entries
    assert annotations_task.queue_due_annotations(db, project, entries) == 0
    assert len(_tasks(db)) == 1


def test_nothing_is_queued_without_a_decision_model(
    project: Project, db: Session
) -> None:
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-x")
    _write_source(project_dir(project), "results/study.nc")

    store.convert_project_source(project, "results/study.nc")

    assert (project_dir(project) / "results/study.record").is_dir()
    assert _tasks(db) == []


def test_a_converted_upload_queues_its_classification(
    project: Project, db: Session
) -> None:
    _configure_decision_model(db)
    upload_id, staged = stage_upload(project, "grid.nc")
    sited_network().export_to_netcdf(staged)

    result = store.convert_upload(project, upload_id)

    assert result["path"] == "networks/grid.record"
    (task,) = _tasks(db)
    assert task.kind == "annotate"
    assert task.payload == {
        "project_id": str(project.id),
        "path": "networks/grid.record",
    }


def test_a_queueing_failure_does_not_fail_the_conversion(
    project: Project,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _configure_decision_model(db)
    _write_source(project_dir(project), "results/study.nc")

    def boom(*_args: object, **_kwargs: object) -> Task:
        msg = "queue down"
        raise RuntimeError(msg)

    monkeypatch.setattr(annotations_task, "enqueue_task", boom)
    caplog.set_level(logging.WARNING, logger=annotations_task.logger.name)

    store.convert_project_source(project, "results/study.nc")

    assert (project_dir(project) / "results/study.record").is_dir()
    assert _tasks(db) == []
    warning = next(r for r in caplog.records if r.levelno == logging.WARNING)
    assert "follow-ups" in warning.getMessage()
    assert warning.exc_info is not None
    assert warning.path == "results/study.record"  # type: ignore[attr-defined]
    # the record stands ready and the listing's catch-up queues it later
    entries = store.scan_project_networks(project, live=False).entries
    assert [e.state for e in entries] == ["ready"]
