"""The human pill's regeneration flow: `regenerate_figure_flow` reruns a
bundle's stored script through `execution.run_figure_script` and re-validates the
result through `replace_figure_json`, and the route that queues it.
"""

import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.kernel.workdir import app_dir
from pypsa_app.backend.services import execution as execution_module
from pypsa_app.backend.services.figures.bundles import (
    FigureMeta,
    create_bundle,
    read_bundle,
)
from pypsa_app.backend.tasks import flows
from runner.percall.figure_run import FigureRunRequest, FigureRunResult
from tests.helpers.networks import add_network
from tests.helpers.users import add_member, add_project, add_user, authenticate_as

pytestmark = pytest.mark.prefect

SCRIPT = "print('hello')\n"

VALID_FIGURE_JSON = json.dumps(
    {
        "version": 1,
        "option": {"series": [{"type": "bar", "data": [1, 2, 3]}]},
        "datasets": {},
    }
).encode()

OTHER_VALID_FIGURE_JSON = json.dumps(
    {
        "version": 1,
        "option": {"series": [{"type": "line", "data": [4, 5, 6]}]},
        "datasets": {},
    }
)

INVALID_FIGURE_JSON = json.dumps(
    {
        "version": 1,
        "option": {"backgroundColor": "red", "series": [{"type": "line"}]},
        "datasets": {},
    }
)


def _meta(**overrides: object) -> FigureMeta:
    defaults: dict[str, object] = {"title": "Chart", "networks": "custom"}
    defaults.update(overrides)
    return FigureMeta(**defaults)


def _canned_result(**overrides: object) -> FigureRunResult:
    defaults: dict[str, object] = {
        "ok": True,
        "figure_json": OTHER_VALID_FIGURE_JSON,
        "stdout": "",
        "stderr": "",
        "exit_code": 0,
        "timed_out": False,
        "error": None,
    }
    defaults.update(overrides)
    return FigureRunResult.model_validate(defaults)


def _figure_bundle_dir(project, figure_id: str):
    return app_dir(project) / "figures" / figure_id


# ---------------------------------------------------------------------------
# The flow, called directly (canned execution.run_figure_script)
# ---------------------------------------------------------------------------


def test_flow_with_an_ok_result_rewrites_figure_json_and_bumps_updated_at(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    figure_id = create_bundle(
        project, figure_json=VALID_FIGURE_JSON, script=SCRIPT, meta=_meta()
    )
    before = read_bundle(project, figure_id)

    async def fake(_request: FigureRunRequest) -> FigureRunResult:
        return _canned_result()

    monkeypatch.setattr(execution_module, "run_figure_script", fake)

    result = flows.regenerate_figure_flow(
        project_id=str(project.id), figure_id=figure_id, user_id=str(user.id)
    )

    assert result["status"] == "success", result
    on_disk = json.loads(
        (_figure_bundle_dir(project, figure_id) / "figure.json").read_bytes()
    )
    assert on_disk == json.loads(OTHER_VALID_FIGURE_JSON)
    after = read_bundle(project, figure_id)
    assert after.meta.updated_at > before.meta.updated_at
    assert after.meta.created_at == before.meta.created_at


def test_flow_with_a_failing_result_yields_an_error_carrying_the_scripts_text(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    figure_id = create_bundle(
        project, figure_json=VALID_FIGURE_JSON, script=SCRIPT, meta=_meta()
    )

    async def fake(_request: FigureRunRequest) -> FigureRunResult:
        return _canned_result(
            ok=False,
            figure_json=None,
            error="The script exited with 1",
            stderr="Traceback (most recent call last):\nValueError: boom",
        )

    monkeypatch.setattr(execution_module, "run_figure_script", fake)

    result = flows.regenerate_figure_flow(
        project_id=str(project.id), figure_id=figure_id, user_id=str(user.id)
    )

    assert result["status"] == "error"
    assert "The script exited with 1" in result["error"]
    assert "ValueError: boom" in result["error"]
    # The stored bundle is untouched by a failed run.
    on_disk = json.loads(
        (_figure_bundle_dir(project, figure_id) / "figure.json").read_bytes()
    )
    assert on_disk == json.loads(VALID_FIGURE_JSON)


def test_flow_with_a_failing_result_relativises_the_workdir_and_record_paths(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A traceback naming the host workdir or a network's record path must
    not leak either into the client-facing error (see backend/errors.py).

    A promoted network's record lives under the workdir itself
    (`.pypsa-app/networks/<id>`), so the record_path replace must run before
    the workdir is relativised to ".": relativising the workdir first would
    already swallow the record path's prefix and the record_path replace
    would never match.
    """
    user = add_user(db)
    project = add_project(db, user)
    figure_id = create_bundle(
        project, figure_json=VALID_FIGURE_JSON, script=SCRIPT, meta=_meta()
    )
    network = add_network(db, project)
    record_dir = app_dir(project) / "networks" / str(network.id)
    record_dir.mkdir(parents=True)
    network.record_path = str(record_dir)
    db.add(network)
    db.commit()

    async def fake(_request: FigureRunRequest) -> FigureRunResult:
        return _canned_result(
            ok=False,
            figure_json=None,
            error="The script exited with 1",
            stderr=(
                "Traceback (most recent call last):\n"
                f"ValueError: boom reading {record_dir}/network.nc"
            ),
        )

    monkeypatch.setattr(execution_module, "run_figure_script", fake)

    result = flows.regenerate_figure_flow(
        project_id=str(project.id), figure_id=figure_id, user_id=str(user.id)
    )

    assert result["status"] == "error"
    assert str(record_dir) not in result["error"]
    assert f"<record {network.id}>" in result["error"]
    assert "networks/" not in result["error"]


def test_flow_with_an_invalid_canned_figure_json_yields_validator_findings(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    figure_id = create_bundle(
        project, figure_json=VALID_FIGURE_JSON, script=SCRIPT, meta=_meta()
    )

    async def fake(_request: FigureRunRequest) -> FigureRunResult:
        return _canned_result(figure_json=INVALID_FIGURE_JSON)

    monkeypatch.setattr(execution_module, "run_figure_script", fake)

    result = flows.regenerate_figure_flow(
        project_id=str(project.id), figure_id=figure_id, user_id=str(user.id)
    )

    assert result["status"] == "error"
    assert "backgroundColor" in result["error"]
    on_disk = json.loads(
        (_figure_bundle_dir(project, figure_id) / "figure.json").read_bytes()
    )
    assert on_disk == json.loads(VALID_FIGURE_JSON)


def test_flow_of_an_unknown_figure_is_an_error(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(db)
    project = add_project(db, user)

    async def fake(
        _request: FigureRunRequest,
    ) -> FigureRunResult:  # pragma: no cover - never reached
        raise AssertionError("execution.run_figure_script must not be called")

    monkeypatch.setattr(execution_module, "run_figure_script", fake)

    result = flows.regenerate_figure_flow(
        project_id=str(project.id), figure_id=uuid.uuid4().hex, user_id=str(user.id)
    )

    assert result["status"] == "error"
    assert result["error"] == "Figure not found"


# ---------------------------------------------------------------------------
# The route
# ---------------------------------------------------------------------------


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((projects_router, "/projects"))


def test_route_queues_a_task(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    figure_id = create_bundle(
        project, figure_json=VALID_FIGURE_JSON, script=SCRIPT, meta=_meta()
    )
    authenticate_as(app, owner)

    async def fake(_request: FigureRunRequest) -> FigureRunResult:
        return _canned_result()

    monkeypatch.setattr(execution_module, "run_figure_script", fake)

    res = TestClient(app).post(f"/projects/{project.id}/figures/{figure_id}/regenerate")

    assert res.status_code == 202, res.text
    assert res.json()["task_id"]


def test_route_404s_an_unknown_bundle(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    res = TestClient(app).post(
        f"/projects/{project.id}/figures/{uuid.uuid4().hex}/regenerate"
    )

    assert res.status_code == 404


def test_route_422s_a_bundle_the_app_drew_without_a_script(
    app: FastAPI, db: Session
) -> None:
    """An app-drawn chart has an empty generate.py and `regenerable` False:
    the route refuses before queuing, naming why."""
    owner = add_user(db)
    project = add_project(db, owner)
    figure_id = create_bundle(
        project, figure_json=VALID_FIGURE_JSON, script="", meta=_meta()
    )
    authenticate_as(app, owner)

    res = TestClient(app).post(f"/projects/{project.id}/figures/{figure_id}/regenerate")

    assert res.status_code == 422, res.text
    assert "no script" in res.json()["detail"]


def test_route_is_403_for_a_viewer(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    figure_id = create_bundle(
        project, figure_json=VALID_FIGURE_JSON, script=SCRIPT, meta=_meta()
    )
    viewer = add_user(db)
    add_member(db, project, viewer)
    authenticate_as(app, viewer)

    res = TestClient(app).post(f"/projects/{project.id}/figures/{figure_id}/regenerate")

    assert res.status_code == 403
