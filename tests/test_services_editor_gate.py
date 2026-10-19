"""The EDITOR gate lives in each write service, not only at the route.

Every service takes an ``Access`` built by ``effective_role`` over real rows. A
viewer's is refused before any write, an editor's gets past the gate (the later,
unrelated refusal each test expects proves it did).
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.errors import ForbiddenError
from pypsa_app.backend.models import (
    AgentMonitor,
    BackendType,
    ComputeBackendRow,
    Job,
    Project,
    ProjectRole,
    Report,
    Run,
    Task,
    User,
)
from pypsa_app.backend.policy import Access, effective_role
from pypsa_app.backend.services.agent import monitors
from pypsa_app.backend.services.agent.artifacts import (
    ArtifactError,
    edit_artifact,
    write_artifact,
)
from pypsa_app.backend.services.agent.backends import (
    BackendRegistrationError,
    add_backend,
)
from pypsa_app.backend.services.agent.bundle import BundleError, submit_bundle
from pypsa_app.backend.services.agent.session_report import (
    edit_session_report,
    save_session_report,
)
from pypsa_app.backend.services.agent.skills import (
    RunNotInProjectError,
    close_study_for_run,
)
from pypsa_app.backend.services.projects.workflow import (
    WorkflowRequestError,
    clone_project_workflow,
)
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.access import RunRequestError
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.services.runs.dispatch import RunCreateParams, dispatch_run
from tests.helpers.agent import mint_turn
from tests.helpers.users import add_member, add_project, add_user, authenticate_as

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((projects_router, "/projects"))


def _access(db: Session, project: Project, user: User) -> Access:
    db.refresh(project)
    return effective_role(user, project, instance_visible_enabled=False)


class Setup:
    """A project with an owner, a viewer, an editor, and a session of the owner's."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.owner = add_user(db)
        self.project = add_project(db, self.owner)
        viewer = add_user(db)
        editor = add_user(db)
        add_member(db, self.project, viewer, ProjectRole.VIEWER)
        add_member(db, self.project, editor, ProjectRole.EDITOR)
        self.viewer = _access(db, self.project, viewer)
        self.editor = _access(db, self.project, editor)
        self.session = mint_turn(db, self.owner, self.project)

    def count(self) -> dict[str, int]:
        return {
            model.__name__: self.db.scalar(select(func.count()).select_from(model))
            for model in (Run, Task, Report, AgentMonitor, Job)
        }


@pytest.fixture
def setup(db: Session) -> Setup:
    return Setup(db)


def _remote_backend() -> ComputeBackendRow:
    return ComputeBackendRow(name="remote", type=BackendType.SLURM_SSH)


async def _dispatch(s: Setup, access: Access) -> None:
    await dispatch_run(
        s.db,
        access=access,
        backend=_remote_backend(),
        params=RunCreateParams(workflow="wf", snakemake_args=["--touch"]),
    )


async def _bundle(s: Setup, access: Access) -> None:
    await submit_bundle(
        s.db, access=access, session=s.session, backend=_remote_backend()
    )


async def _clone(s: Setup, access: Access) -> None:
    await clone_project_workflow(s.db, access, "not-a-workflow", None)


def _cancel(s: Setup, access: Access) -> None:
    run = Run(project_id=s.project.id, workflow="wf")
    control.cancel_run(s.db, access, run)


def _cancel_follow_up(s: Setup, access: Access) -> None:
    run = Run(project_id=s.project.id, workflow="wf")
    control.cancel_and_follow_up(s.db, access, run, add_task=lambda *_a, **_k: None)


def _cancel_session(s: Setup, access: Access) -> None:
    run = Run(project_id=s.project.id, workflow="wf")
    control.cancel_session_run(s.db, access, run, s.session.id)


def _close_study(s: Setup, access: Access) -> None:
    close_study_for_run(s.db, access, uuid.uuid4())


def _save_report(s: Setup, access: Access) -> None:
    save_session_report(s.db, access, s.session, expected=None, markdown="x")


def _edit_report(s: Setup, access: Access) -> None:
    edit_session_report(s.db, access, s.session, "", "x")


def _write_artifact(s: Setup, access: Access) -> None:
    write_artifact(s.db, access, s.session, "nope.yaml", "x")


def _edit_artifact(s: Setup, access: Access) -> None:
    edit_artifact(s.db, access, s.session, "nope.yaml", "a", "b")


def _arm(s: Setup, access: Access) -> None:
    monitors.arm_by_subject(
        s.db, access=access, session=s.session, subject_id=uuid.uuid4(), timeout=None
    )


def _add_backend(s: Setup, access: Access) -> None:
    add_backend(s.db, access, BackendRegistry(), alias="z3")


SYNC_CASES = {
    "cancel_run": (_cancel,),
    "cancel_and_follow_up": (_cancel_follow_up,),
    "cancel_session_run": (_cancel_session,),
    "close_study_for_run": (_close_study,),
    "save_session_report": (_save_report,),
    "edit_session_report": (_edit_report,),
    "write_artifact": (_write_artifact,),
    "edit_artifact": (_edit_artifact,),
    "arm_by_subject": (_arm,),
    "add_backend": (_add_backend,),
}
# The refusal an editor meets once past the gate. The services missing here
# succeed for an editor, which their own suites cover.
SYNC_EDITOR_REFUSALS: dict[str, type[Exception]] = {
    "cancel_session_run": control.RunNotCancellableError,
    "close_study_for_run": RunNotInProjectError,
    "write_artifact": ArtifactError,
    "edit_artifact": ArtifactError,
    "arm_by_subject": monitors.MonitorSubjectNotFoundError,
    "add_backend": BackendRegistrationError,
}
ASYNC_CASES = {
    "dispatch_run": (_dispatch, RunRequestError),
    "submit_bundle": (_bundle, BundleError),
    "clone_project_workflow": (_clone, WorkflowRequestError),
}


@pytest.mark.parametrize("name", sorted(SYNC_CASES))
def test_a_viewer_is_refused_before_any_write(name: str, setup: Setup) -> None:
    (call,) = SYNC_CASES[name]
    before = setup.count()

    with pytest.raises(ForbiddenError) as exc:
        call(setup, setup.viewer)

    assert exc.value.status_code == 403
    assert exc.value.detail == "You need the editor role on this project."
    assert setup.count() == before


@pytest.mark.parametrize("name", sorted(ASYNC_CASES))
async def test_a_viewer_is_refused_before_any_async_write(
    name: str, setup: Setup
) -> None:
    call, _ = ASYNC_CASES[name]
    before = setup.count()

    with pytest.raises(ForbiddenError):
        await call(setup, setup.viewer)

    assert setup.count() == before


@pytest.mark.parametrize("name", sorted(SYNC_EDITOR_REFUSALS))
def test_an_editor_gets_past_the_gate(name: str, setup: Setup) -> None:
    (call,) = SYNC_CASES[name]

    with pytest.raises(SYNC_EDITOR_REFUSALS[name]):
        call(setup, setup.editor)


@pytest.mark.parametrize("name", sorted(ASYNC_CASES))
async def test_an_editor_gets_past_the_async_gate(name: str, setup: Setup) -> None:
    call, refusal = ASYNC_CASES[name]

    with pytest.raises(refusal):
        await call(setup, setup.editor)


# --- public routes: the same 403 for a viewer, 404 for a stranger -----------


def _route_calls(project: Project):
    return [
        ("post", f"/projects/{project.id}/workflow", {}),
        ("post", f"/projects/{project.id}/close-study", {"run_id": str(uuid.uuid4())}),
    ]


def test_routes_answer_403_for_a_viewer_and_404_for_a_stranger(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    stranger = add_user(db)
    client = TestClient(app)

    authenticate_as(app, viewer)
    for method, url, body in _route_calls(project):
        res = getattr(client, method)(url, json=body)
        assert res.status_code == 403, url
        assert res.json()["detail"] == "You need the editor role on this project."

    authenticate_as(app, stranger)
    for method, url, body in _route_calls(project):
        res = getattr(client, method)(url, json=body)
        assert res.status_code == 404, url
        assert res.json()["detail"] == "Project not found"
