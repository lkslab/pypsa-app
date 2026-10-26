"""A converted record carries its workflow's currency in its stamp, and the
records converted before stamps did gain it on the next listing."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pypsa_app.backend.api.routes.project_networks import router
from pypsa_app.backend.kernel.record import read_stamp, record_version, restamp
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import Run, RunStatus, User
from pypsa_app.backend.services.networks import store
from pypsa_app.backend.services.networks.currency import (
    backfill_currency,
    workflow_currency,
)
from tests.helpers.git import mark_checkout
from tests.helpers.networks import add_record_network, stamp_record
from tests.helpers.users import add_project

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

EUR_WORKFLOW = "git@github.com:lkslab/pypsa-eur.git"


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((router, "/projects"))


@pytest.fixture
def env(app: FastAPI, db: Session) -> tuple[FastAPI, Project, Path]:
    system = db.scalar(select(User).where(User.username == "system"))
    project = add_project(db, system)
    project.workflow_url = EUR_WORKFLOW
    db.commit()
    root = project_dir(project)
    mark_checkout(root)
    return app, project, root


def _write_nc(path: Path) -> None:
    n = pypsa.Network(name="tiny")
    n.set_snapshots(pd.date_range("2024-01-01", periods=3, freq="h"))
    n.add("Bus", "b0")
    path.parent.mkdir(parents=True, exist_ok=True)
    n.export_to_netcdf(path)


@pytest.mark.parametrize(
    ("url", "currency"),
    [
        (EUR_WORKFLOW, "EUR"),
        ("https://github.com/lkslab/pypsa-eur", "EUR"),
        ("https://example.org/someone/their-model.git", None),
        (None, None),
    ],
)
def test_workflow_currency_is_the_curated_profiles(
    url: str | None, currency: str | None
) -> None:
    assert workflow_currency(url) == currency


def test_a_runs_record_is_stamped_with_the_workflows_currency(env, db: Session) -> None:
    _app, project, root = env
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow=EUR_WORKFLOW,
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()
    _write_nc(root / "results" / "networks" / "solved.nc")

    store.convert_project_source(project, "results/networks/solved.nc", run=run)

    stamp = read_stamp(root / "results" / "networks" / "solved.record")
    assert stamp is not None
    assert (stamp.run_id, stamp.currency) == (str(run.id), "EUR")


def test_a_record_without_a_run_takes_the_projects_workflow(env) -> None:
    _app, project, root = env
    _write_nc(root / "study.nc")

    store.convert_project_source(project, "study.nc")

    stamp = read_stamp(root / "study.record")
    assert stamp is not None
    assert (stamp.run_id, stamp.currency) == (None, "EUR")


def test_an_uncurated_workflow_stamps_no_currency(env, db: Session) -> None:
    _app, project, root = env
    project.workflow_url = "https://example.org/someone/their-model.git"
    db.commit()
    _write_nc(root / "study.nc")

    store.convert_project_source(project, "study.nc")

    stamp = read_stamp(root / "study.record")
    assert stamp is not None
    assert stamp.currency is None


def test_the_listing_backfills_the_currency_keeping_the_records_version(
    env,
) -> None:
    """A record stamped before stamps carried a currency reads the project's
    on the next listing, with its version (what annotations, seeds and
    summaries key on) untouched; a workflow's own record stays unstamped."""
    app, project, root = env
    n = pypsa.Network(name="old")
    n.add("Bus", "b")
    add_record_network(project, "networks/old.record", n)
    stamp_record(project, "networks/old.record", name="old")
    add_record_network(project, "networks/raw.record", n)
    before = record_version(root / "networks" / "old.record")
    assert read_stamp(root / "networks" / "old.record").currency is None

    res = TestClient(app).get(f"/projects/{project.id}/networks")
    assert res.status_code == 200, res.text

    stamp = read_stamp(root / "networks" / "old.record")
    assert stamp is not None
    assert stamp.currency == "EUR"
    assert record_version(root / "networks" / "old.record") == before
    assert read_stamp(root / "networks" / "raw.record") is None


def test_backfill_leaves_a_record_that_names_its_currency(env) -> None:
    _app, project, root = env
    n = pypsa.Network(name="usd")
    n.add("Bus", "b")
    add_record_network(project, "networks/usd.record", n)
    stamp_record(project, "networks/usd.record", name="usd")
    record = root / "networks" / "usd.record"
    stamped = read_stamp(record).model_copy(update={"currency": "USD"})
    restamp(record, stamped)
    entries = store.scan_project_networks(project, live=False).entries

    backfill_currency(project, entries)

    assert read_stamp(record).currency == "USD"
