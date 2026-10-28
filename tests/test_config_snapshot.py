"""Run config snapshot tests, covering the fetch service and the route that serves it.

The snapshot is captured once at creation. The service never raises into the
creation path, and the content itself stays out of list payloads.
"""

import uuid

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
    User,
)
from pypsa_app.backend.services.runs.config_snapshot import (
    fetch_config_snapshot,
    run_config_snapshot,
)
from tests.helpers.users import add_project

WORKFLOW = "https://github.com/PyPSA/pypsa-eur"
CONFIGFILE = "config/test/config.validator.yaml"
RAW_URL = (
    "https://raw.githubusercontent.com/PyPSA/pypsa-eur/HEAD/"
    "config/test/config.validator.yaml"
)
CONFIG_BODY = "run:\n  name: test\n"


# --- service seam ---------------------------------------------------------


@respx.mock
def test_fetch_returns_content_for_github_url() -> None:
    respx.get(RAW_URL).mock(return_value=httpx.Response(200, text=CONFIG_BODY))

    assert fetch_config_snapshot(WORKFLOW, CONFIGFILE, None) == CONFIG_BODY


@respx.mock
def test_fetch_uses_the_given_ref() -> None:
    ref_url = (
        "https://raw.githubusercontent.com/PyPSA/pypsa-eur/v1.0/"
        "config/test/config.validator.yaml"
    )
    respx.get(ref_url).mock(return_value=httpx.Response(200, text=CONFIG_BODY))

    assert fetch_config_snapshot(WORKFLOW, CONFIGFILE, "v1.0") == CONFIG_BODY


@respx.mock
def test_fetch_returns_none_on_404() -> None:
    respx.get(RAW_URL).mock(return_value=httpx.Response(404, text="nope"))

    assert fetch_config_snapshot(WORKFLOW, CONFIGFILE, None) is None


@respx.mock
def test_fetch_returns_none_on_timeout() -> None:
    respx.get(RAW_URL).mock(side_effect=httpx.TimeoutException("slow"))

    assert fetch_config_snapshot(WORKFLOW, CONFIGFILE, None) is None


def test_fetch_returns_none_for_non_github_host() -> None:
    assert fetch_config_snapshot("https://gitlab.com/foo/bar", CONFIGFILE, None) is None


def test_a_bundle_runs_config_is_read_from_the_submission_folder(
    db: Session,
) -> None:
    project = add_project(db, _admin(db))
    configfile = f".pypsa-app/sessions/{uuid.uuid4()}/runs/1/config.yaml"
    path = project_dir(project) / configfile
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("countries: [DE]\n")
    assert (
        run_config_snapshot(project, WORKFLOW, configfile, None) == "countries: [DE]\n"
    )
    # an unwritten submission is no snapshot, and no remote fetch either
    missing = f".pypsa-app/sessions/{uuid.uuid4()}/runs/2/config.yaml"
    assert run_config_snapshot(project, WORKFLOW, missing, None) is None


def test_fetch_returns_none_without_a_configfile() -> None:
    assert fetch_config_snapshot(WORKFLOW, None, None) is None


# --- route seam -----------------------------------------------------------


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((runs_router, "/runs"))


def _backend(db: Session) -> ComputeBackendRow:
    existing = db.scalar(select(ComputeBackendRow))
    if existing:
        return existing
    b = ComputeBackendRow(name="local", type=BackendType.SLURM_SSH)
    db.add(b)
    db.commit()
    return b


def _admin(db: Session) -> User:
    return db.scalar(select(User).where(User.username == "system"))


def _add_run(db: Session, project: Project, config_snapshot: str | None) -> Run:
    run = Run(
        id=uuid.uuid4(),
        backend_id=_backend(db).id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.COMPLETED,
        config_snapshot=config_snapshot,
    )
    db.add(run)
    db.commit()
    return run


def test_config_endpoint_returns_the_snapshot_text(app: FastAPI, db: Session) -> None:
    run = _add_run(db, add_project(db, _admin(db)), CONFIG_BODY)

    res = TestClient(app).get(f"/runs/{run.id}/config")

    assert res.status_code == 200
    assert res.text == CONFIG_BODY
    assert res.headers["content-type"].startswith("text/plain")


def test_config_endpoint_404_for_a_legacy_run(app: FastAPI, db: Session) -> None:
    run = _add_run(db, add_project(db, _admin(db)), None)

    res = TestClient(app).get(f"/runs/{run.id}/config")

    assert res.status_code == 404


def test_config_endpoint_404_for_an_unknown_run(app: FastAPI) -> None:
    assert TestClient(app).get(f"/runs/{uuid.uuid4()}/config").status_code == 404


def test_has_config_snapshot_flag_in_responses(app: FastAPI, db: Session) -> None:
    project = add_project(db, _admin(db))
    with_snap = _add_run(db, project, CONFIG_BODY)
    without_snap = _add_run(db, project, None)
    client = TestClient(app)

    detail = client.get(f"/runs/{with_snap.id}").json()
    assert detail["has_config_snapshot"] is True
    # The content itself is never on the detail payload, only the flag.
    assert "config_snapshot" not in detail

    listed = {r["id"]: r for r in client.get("/runs/").json()["data"]}
    assert listed[str(with_snap.id)]["has_config_snapshot"] is True
    assert listed[str(without_snap.id)]["has_config_snapshot"] is False
    # List payloads never carry the snapshot content.
    assert "config_snapshot" not in listed[str(with_snap.id)]
