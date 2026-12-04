"""Every service that takes an ``Access`` states its role gate, and a census proves it.

A walk over ``pypsa_app.backend.services`` collects each public function with an
``Access`` parameter and refuses one that is in neither table below: ``GATED``
(a write, with the least role it needs) or ``READS`` (touches nothing a viewer may
not). A sqlite write tracer and a workdir snapshot then check the tables against
behaviour. A call below a gated service's role (a viewer's, or a non-member's for a
viewer-gated one) is refused with the role sentence before any statement or file
write, and the call at the minimum role gets past the gate. A viewer's call to a
read leaves no trace at all.

The route half asserts the dependencies answer "may see" only (no ``minimum``)
and that the 403 and 404 a route gives come from the service and the ladder.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Self

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import event

import pypsa_app.backend.services as services_pkg
from pypsa_app.backend.api import deps
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.api.routes.project_members import router as members_router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.api.routes.reports import router as reports_router
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.database import get_engine
from pypsa_app.backend.errors import DomainError, ForbiddenError
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Project,
    ProjectRole,
    Report,
    Run,
    User,
)
from pypsa_app.backend.schemas.agent import AgentSessionCreate, ReportChartRef
from pypsa_app.backend.schemas.boards import AddEntry, PlaceDefinition
from pypsa_app.backend.schemas.project import ProjectUpdate
from pypsa_app.backend.schemas.study import Bundle
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from pypsa_app.backend.services.access.policy import Access, effective_role
from pypsa_app.backend.services.agent import (
    chart_readback,
    monitors,
    turn_actions,
    turn_open,
    versions,
)
from pypsa_app.backend.services.agent import files as agent_files
from pypsa_app.backend.services.agent import fork as agent_fork
from pypsa_app.backend.services.agent.backends import add_backend
from pypsa_app.backend.services.agent.session import create_session
from pypsa_app.backend.services.agent.skills import close_study_for_run
from pypsa_app.backend.services.boards import service as boards_service
from pypsa_app.backend.services.metering import run_cost
from pypsa_app.backend.services.networks import ingest, records
from pypsa_app.backend.services.projects import delete, members, workdir
from pypsa_app.backend.services.projects import project as project_service
from pypsa_app.backend.services.projects.workflow import clone_project_workflow
from pypsa_app.backend.services.reports import document as report_service
from pypsa_app.backend.services.runs import control, dispatch
from pypsa_app.backend.services.runs.dispatch import RunCreateParams
from pypsa_app.backend.services.runs.queries import load_run, run_response, run_summary
from pypsa_app.backend.services.study import edit as study_edit
from pypsa_app.backend.services.study.review import fold_for_review
from pypsa_app.backend.services.study.submit import submit_bundle
from pypsa_app.backend.workdir.paths import ensure_app_dir, project_dir
from tests.support.agent import mint_turn
from tests.support.agent_monitors import add_run
from tests.support.study import bundle_doc
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
    editor_access,
)

if TYPE_CHECKING:
    from fastapi import APIRouter, FastAPI
    from sqlalchemy.engine import Connection
    from sqlalchemy.orm import Session

OWNER, EDITOR, VIEWER = ProjectRole.OWNER, ProjectRole.EDITOR, ProjectRole.VIEWER
WRITE_VERBS = {"INSERT", "UPDATE", "DELETE"}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return (
        (projects_router, "/projects"),
        (members_router, "/projects"),
        (reports_router, "/reports"),
        (runs_router, "/runs"),
        (agent_router, "/agent"),
    )


def _access(db: Session, project: Project, user: User) -> Access:
    db.refresh(project)
    return effective_role(user, project, instance_visible_enabled=False)


class Setup:
    """A project with an owner, a viewer, an editor, a session and a report."""

    def __init__(self, db: Session) -> None:
        self.db = db
        owner = add_user(db)
        self.project = add_project(db, owner)
        viewer = add_user(db)
        editor = add_user(db)
        add_member(db, self.project, viewer, ProjectRole.VIEWER)
        add_member(db, self.project, editor, ProjectRole.EDITOR)
        ensure_app_dir(self.project)
        self.viewer = _access(db, self.project, viewer)
        self.editor = _access(db, self.project, editor)
        self.owner = _access(db, self.project, owner)
        self.outsider = _access(db, self.project, add_user(db))
        self.session = mint_turn(db, owner, self.project)
        report = report_service.load_report(
            db, report_service.create_report(db, self.owner, "R", "").id
        )
        assert report is not None
        self.report = report
        backend = ComputeBackendRow(name="stored", type=BackendType.SLURM_SSH)
        db.add(backend)
        db.flush()
        stored = add_run(db, project=self.project)
        stored.backend_id = backend.id
        db.commit()
        self.stored_run_id = stored.id

    def run(self) -> Run:
        """A run that exists only in memory, for the writes that refuse first."""
        return Run(id=uuid.uuid4(), project_id=self.project.id, workflow="wf")

    def stored_run(self) -> Run:
        run = load_run(self.db, self.stored_run_id)
        assert run is not None
        return run


def _remote_backend() -> ComputeBackendRow:
    return ComputeBackendRow(name="remote", type=BackendType.SLURM_SSH)


Call = Callable[[Setup, Access], Any]


def _id() -> uuid.UUID:
    return uuid.uuid4()


def _bundle() -> Bundle:
    return Bundle.model_validate(bundle_doc())


# name -> (call, least role). Keys are "module.function".
GATED: dict[str, tuple[Call, ProjectRole]] = {
    "members.add_member": (
        lambda s, a: members.add_member(
            s.db, a, user_id=_id(), role=ProjectRole.VIEWER
        ),
        OWNER,
    ),
    "members.change_role": (
        lambda s, a: members.change_role(
            s.db, a, user_id=_id(), role=ProjectRole.VIEWER
        ),
        OWNER,
    ),
    "members.remove_member": (
        lambda s, a: members.remove_member(s.db, a, user_id=_id()),
        OWNER,
    ),
    "members.lookup_users": (lambda s, a: members.lookup_users(s.db, a, "x"), OWNER),
    "project.update_project": (
        lambda s, a: project_service.update_project(
            s.db, a, ProjectUpdate(name="renamed")
        ),
        OWNER,
    ),
    "delete.delete_project": (
        lambda s, a: delete.delete_project(s.db, a, add_task=lambda *_a, **_k: None),
        OWNER,
    ),
    "ingest.stage_upload_file": (
        lambda s, a: ingest.stage_upload_file(s.db, a, "a.nc", iter([b"x"])),
        EDITOR,
    ),
    "ingest.stage_upload_url": (
        lambda s, a: ingest.stage_upload_url(s.db, a, "http://127.0.0.1/a.nc"),
        EDITOR,
    ),
    "records.delete_network": (
        lambda _s, a: records.delete_network(a, "n.record"),
        EDITOR,
    ),
    "workdir.upload_workdir_file": (
        lambda s, a: workdir.upload_workdir_file(s.db, a, "a.txt", iter([b"x"])),
        EDITOR,
    ),
    "workdir.write_workdir_file": (
        lambda s, a: workdir.write_workdir_file(s.db, a, "a.txt", "x"),
        EDITOR,
    ),
    "document.create_report": (
        lambda s, a: report_service.create_report(s.db, a, "R2", ""),
        EDITOR,
    ),
    "turn_actions.create_report_action": (
        lambda s, a: turn_actions.create_report_action(s.db, a, "R4"),
        EDITOR,
    ),
    "document.add_report": (
        lambda s, a: report_service.add_report(s.db, a, "R3", ""),
        EDITOR,
    ),
    "document.save_report": (
        lambda s, a: report_service.save_report(
            s.db, a, s.report, expected=None, name="x", markdown=None
        ),
        EDITOR,
    ),
    "document.edit_report": (
        lambda s, a: report_service.edit_report(s.db, a, s.report, "", "x"),
        EDITOR,
    ),
    "document.append_report": (
        lambda s, a: report_service.append_report(s.db, a, s.report, "x"),
        EDITOR,
    ),
    "document.delete_report": (
        lambda s, a: report_service.delete_report(s.db, a, s.report),
        EDITOR,
    ),
    "control.cancel_run": (lambda s, a: control.cancel_run(s.db, a, s.run()), EDITOR),
    "control.cancel_and_follow_up": (
        lambda s, a: control.cancel_and_follow_up(
            s.db, a, s.run(), add_task=lambda *_a, **_k: None
        ),
        EDITOR,
    ),
    "control.cancel_session_run": (
        lambda s, a: control.cancel_session_run(s.db, a, s.run(), s.session.id),
        EDITOR,
    ),
    "control.delete_run": (
        lambda s, a: control.delete_run(
            s.db, a, s.run(), add_task=lambda *_a, **_k: None
        ),
        EDITOR,
    ),
    "dispatch.dispatch_run": (
        lambda s, a: dispatch.dispatch_run(
            s.db,
            access=a,
            backend=_remote_backend(),
            params=RunCreateParams(workflow="wf", snakemake_args=["--touch"]),
        ),
        EDITOR,
    ),
    "dispatch.resolve_run_target": (
        lambda s, a: dispatch.resolve_run_target(s.db, access=a),
        EDITOR,
    ),
    "workflow.clone_project_workflow": (
        lambda s, a: clone_project_workflow(s.db, a, "not-a-workflow", None),
        EDITOR,
    ),
    "session.create_session": (
        lambda s, a: create_session(
            s.db,
            a,
            AgentSessionCreate(project_id=s.project.id),
        ),
        EDITOR,
    ),
    "fork.fork_session": (
        lambda s, a: agent_fork.fork_session(s.db, a, a.user, s.session, _id()),
        VIEWER,
    ),
    "turn_open.start_interactive_turn": (
        lambda s, a: turn_open.start_interactive_turn(s.db, a, s.session, "hi"),
        EDITOR,
    ),
    "turn_open.start_regenerate_turn": (
        lambda s, a: turn_open.start_regenerate_turn(s.db, a, s.session, _id()),
        EDITOR,
    ),
    "versions.set_active_version": (
        lambda s, a: versions.set_active_version(s.db, a, s.session, _id(), 1),
        EDITOR,
    ),
    "skills.close_study_for_run": (
        lambda s, a: close_study_for_run(s.db, a, s.session, _id()),
        EDITOR,
    ),
    "edit.settle_spec": (
        lambda s, a: study_edit.settle_spec(s.db, a, s.session, "question", "x", "y"),
        EDITOR,
    ),
    "edit.drop_spec": (
        lambda s, a: study_edit.drop_spec(s.db, a, s.session, "question"),
        EDITOR,
    ),
    "edit.write_bundle": (
        lambda s, a: study_edit.write_bundle(s.db, a, s.session, _bundle()),
        EDITOR,
    ),
    "monitors.arm_by_subject": (
        lambda s, a: monitors.arm_by_subject(
            s.db, access=a, session=s.session, subject_id=_id(), timeout=None
        ),
        EDITOR,
    ),
    "backends.add_backend": (
        lambda s, a: add_backend(s.db, a, alias="z3"),
        EDITOR,
    ),
    "submit.submit_bundle": (
        lambda s, a: submit_bundle(
            s.db, a, s.session, _remote_backend(), require_review=False
        ),
        EDITOR,
    ),
    "review.fold_for_review": (
        lambda s, a: fold_for_review(s.db, a, s.session),
        EDITOR,
    ),
    "turn_actions.save_report_action": (
        lambda s, a: turn_actions.save_report_action(
            s.db, a, s.report.slug, None, expected=None, markdown="x"
        ),
        EDITOR,
    ),
    "turn_actions.edit_report_action": (
        lambda s, a: turn_actions.edit_report_action(
            s.db, a, s.report.slug, None, "", "x"
        ),
        EDITOR,
    ),
    "turn_actions.start_session_run": (
        lambda s, a: turn_actions.start_session_run(
            s.db,
            a,
            s.session,
            configfile="c.yaml",
            targets=None,
            snakemake_args=None,
            pull=None,
            backend=None,
        ),
        EDITOR,
    ),
    "turn_actions.cancel_session_run_action": (
        lambda s, a: turn_actions.cancel_session_run_action(s.db, a, s.session, _id()),
        EDITOR,
    ),
    "turn_actions.clone_session_workflow": (
        lambda s, a: turn_actions.clone_session_workflow(
            s.db, a, s.session, workflow=None, ref=None
        ),
        EDITOR,
    ),
    "turn_actions.submit_session_bundle": (
        lambda s, a: turn_actions.submit_session_bundle(
            s.db,
            a,
            s.session,
            backend=None,
            require_review=False,
        ),
        EDITOR,
    ),
    "turn_actions.arm_session_monitor": (
        lambda s, a: turn_actions.arm_session_monitor(
            s.db, a, s.session, subject_id=_id(), timeout=None
        ),
        EDITOR,
    ),
    "files.read_project_file": (
        lambda s, a: agent_files.read_project_file(s.db, a, "a.txt", 10),
        EDITOR,
    ),
    "files.fetch_project_files": (
        lambda s, a: agent_files.fetch_project_files(s.db, a, ["a.txt"], refresh=False),
        EDITOR,
    ),
    "service.place_charts": (
        lambda s, a: boards_service.place_charts(
            s.db, a, "network", "n.record", [_place_item()], None
        ),
        EDITOR,
    ),
    "service.add_entry": (
        lambda s, a: boards_service.add_entry(
            s.db,
            a,
            "network",
            "n.record",
            AddEntry(definition=_place_item().definition, title="Capacity"),
        ),
        EDITOR,
    ),
    "service.reorder": (
        lambda s, a: boards_service.reorder(s.db, a, "network", "n.record", []),
        EDITOR,
    ),
    "service.remove_entry": (
        lambda s, a: boards_service.remove_entry(
            s.db, a, "network", "n.record", "emissions"
        ),
        EDITOR,
    ),
    "service.restore_entry": (
        lambda s, a: boards_service.restore_entry(
            s.db, a, "network", "n.record", "emissions"
        ),
        EDITOR,
    ),
}


def _place_item() -> PlaceDefinition:
    return PlaceDefinition.model_validate(
        {
            "definition": {
                "source": "capacity_map",
                "networks": ["n.record"],
                "query": {"metric": "optimal_capacity", "bus_carrier": "AC"},
            }
        }
    )


READS: dict[str, Call] = {
    "project.project_response": lambda s, a: project_service.project_response(
        s.project, a
    ),
    "document.report_response": lambda s, a: report_service.report_response(
        s.report, a
    ),
    "document.report_list_item": lambda s, a: report_service.report_list_item(
        s.report, a
    ),
    "queries.run_response": lambda s, a: run_response(s.db, s.stored_run(), a),
    "queries.run_summary": lambda s, a: run_summary(
        run := s.stored_run(), a, run_cost(s.db, run.id)
    ),
    "records.network_detail": lambda s, a: records.network_detail(s.db, a, "n.record"),
    "document.project_reports": lambda s, a: report_service.project_reports(s.db, a),
    "document.report_candidates": lambda s, a: report_service.report_candidates(
        s.db, a
    ),
    "turn_actions.list_reports_action": lambda s, a: turn_actions.list_reports_action(
        s.db, a
    ),
    "document.resolve_report": lambda s, a: report_service.resolve_report(
        s.db, a, s.report.slug
    ),
    "turn_actions.read_report_action": lambda s, a: turn_actions.read_report_action(
        s.db, a, s.report.slug, None
    ),
    "turn_actions.target_report": lambda s, a: turn_actions.target_report(
        s.db, a, s.report.slug, None
    ),
    "turn_actions.session_run_view": lambda s, a: turn_actions.session_run_view(
        s.db, a, s.session, _id(), log_lines=1
    ),
    "service.board": lambda s, a: boards_service.board(s.db, a, "network", "n.record"),
    "service.compare_view": lambda s, a: boards_service.compare_view(
        s.db, a, str(s.stored_run_id)
    ),
    "service.figure": lambda s, a: boards_service.figure(
        s.db, a, "network", "n.record", "balance-week"
    ),
    "chart_readback.read_chart_action": lambda s, a: chart_readback.read_chart_action(
        s.db,
        a,
        s.session.id,
        s.report.id,
        ReportChartRef(surface="report", report=s.report.slug, chart=1),
    ),
}

# ``access.policy`` is the gate itself (``require``, ``satisfies``, ``resolved_role``),
# not a service that acts under one.
CENSUS_SKIPPED_MODULES = {"pypsa_app.backend.services.access.policy"}


def _takes_access(func: Callable[..., object]) -> bool:
    for param in inspect.signature(func).parameters.values():
        annotation = param.annotation
        text = (
            annotation
            if isinstance(annotation, str)
            else getattr(annotation, "__name__", "")
        )
        if text.endswith("Access"):
            return True
    return False


def _census() -> set[str]:
    found: set[str] = set()
    for info in pkgutil.walk_packages(
        services_pkg.__path__, services_pkg.__name__ + "."
    ):
        if info.name in CENSUS_SKIPPED_MODULES:
            continue
        module = importlib.import_module(info.name)
        for name, func in vars(module).items():
            if (
                inspect.isfunction(func)
                and not name.startswith("_")
                and func.__module__ == info.name
                and _takes_access(func)
            ):
                found.add(f"{info.name.rsplit('.', 1)[-1]}.{name}")
    return found


def test_every_service_taking_an_access_is_in_exactly_one_table() -> None:
    census = _census()

    unlisted = sorted(census - GATED.keys() - READS.keys())
    both = sorted(GATED.keys() & READS.keys())
    stale = sorted((GATED.keys() | READS.keys()) - census)

    assert not unlisted, f"classify these in GATED or READS: {unlisted}"
    assert not both, f"in both tables: {both}"
    assert not stale, f"listed but not in the census: {stale}"


class WriteTrace:
    """Statements that write, and a snapshot of the project's workdir."""

    def __init__(self, project: Project) -> None:
        self.project = project
        self.statements: list[str] = []

    def _snapshot(self) -> frozenset[tuple[str, int, int]]:
        root = project_dir(self.project)
        if not root.exists():
            return frozenset()
        return frozenset(
            (str(path.relative_to(root)), path.stat().st_mtime_ns, path.stat().st_size)
            for path in root.rglob("*")
        )

    def __enter__(self) -> Self:
        self.before = self._snapshot()
        event.listen(get_engine(), "before_cursor_execute", self._record)
        return self

    def __exit__(self, *_exc: object) -> None:
        event.remove(get_engine(), "before_cursor_execute", self._record)

    def _record(
        self,
        _conn: Connection,
        _cursor: object,
        statement: str,
        *_rest: object,
    ) -> None:
        verb = statement.lstrip().split(None, 1)[0].upper() if statement.strip() else ""
        if verb in WRITE_VERBS:
            self.statements.append(statement)

    @property
    def files_changed(self) -> bool:
        return self._snapshot() != self.before


async def _call(call: Call, setup: Setup, access: Access) -> object:
    result = call(setup, access)
    if inspect.isawaitable(result):
        return await result  # type: ignore[no-any-return]
    return result


def _sentence(minimum: ProjectRole) -> str:
    return f"You need the {minimum.value} role on this project."


@pytest.mark.parametrize("name", sorted(GATED))
async def test_a_gated_service_refuses_below_its_role_before_any_write(
    name: str, db: Session
) -> None:
    call, minimum = GATED[name]
    setup = Setup(db)
    below = {
        VIEWER: [setup.outsider],
        EDITOR: [setup.viewer],
        OWNER: [setup.viewer, setup.editor],
    }[minimum]

    for access in below:
        with WriteTrace(setup.project) as trace, pytest.raises(ForbiddenError) as exc:
            await _call(call, setup, access)

        assert exc.value.status_code == 403
        assert exc.value.detail == _sentence(minimum)
        assert trace.statements == []
        assert not trace.files_changed


@pytest.mark.parametrize("name", sorted(GATED))
async def test_a_gated_service_lets_its_minimum_role_past_the_gate(
    name: str, db: Session
) -> None:
    call, minimum = GATED[name]
    setup = Setup(db)
    access = {VIEWER: setup.viewer, EDITOR: setup.editor, OWNER: setup.owner}[minimum]

    refusal: Exception | None = None
    try:
        await _call(call, setup, access)
    except Exception as exc:  # noqa: BLE001 - any refusal but the gate's got past it
        refusal = exc

    assert not (
        isinstance(refusal, ForbiddenError) and refusal.detail == _sentence(minimum)
    )


@pytest.mark.parametrize("name", sorted(READS))
async def test_a_read_writes_nothing_for_a_viewer(name: str, db: Session) -> None:
    setup = Setup(db)

    with WriteTrace(setup.project) as trace:
        try:
            await _call(READS[name], setup, setup.viewer)
        except DomainError:
            pass

    assert trace.statements == []
    assert not trace.files_changed


def test_the_tracer_sees_a_write_and_the_snapshot_a_file(db: Session) -> None:
    setup = Setup(db)

    with WriteTrace(setup.project) as trace:
        report_service.create_report(db, setup.editor, "T", "x")

    assert any(s.lstrip().upper().startswith("INSERT") for s in trace.statements)

    with WriteTrace(setup.project) as trace:
        root = project_dir(setup.project)
        root.mkdir(parents=True, exist_ok=True)
        (root / "traced.txt").write_text("x")

    assert trace.files_changed


# --- dependencies answer "may see" only ----------------------------------------


@pytest.mark.parametrize(
    "dependency",
    [
        deps.require_project,
        deps.require_report,
        deps.require_run,
        deps.require_editable_session,
        deps.resolve_body_project,
    ],
)
def test_a_dependency_takes_no_minimum_role(dependency: Callable[..., Any]) -> None:
    assert "minimum" not in inspect.signature(dependency).parameters


def test_the_loaders_return_none_for_an_unknown_id_and_load_members(
    db: Session,
) -> None:
    setup = Setup(db)
    run = add_run(db, project=setup.project)

    assert report_service.load_report(db, uuid.uuid4()) is None
    assert load_run(db, uuid.uuid4()) is None
    report = report_service.load_report(db, setup.report.id)
    loaded_run = load_run(db, run.id)
    assert report is not None
    assert loaded_run is not None
    assert "members" in report.project.__dict__
    assert "members" in loaded_run.project.__dict__


def test_require_editable_session_loads_the_projects_members(db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    session = mint_turn(db, owner, project)
    db.expire_all()

    request = Request({"type": "http", "method": "GET", "path": "/x", "headers": []})
    result = deps.require_editable_session(request, session.id, db, owner)

    assert "members" in result.model.project.__dict__
    assert result.access.role == ProjectRole.OWNER


# --- routes: the same 403 for a viewer, 404 for a stranger -----------------------


def _route_calls(project: Project, report: Report):
    editor_sentence = _sentence(EDITOR)
    owner_sentence = _sentence(OWNER)
    return [
        (
            "post",
            f"/projects/{project.id}/workflow",
            {},
            editor_sentence,
            "Project not found",
        ),
        (
            "patch",
            f"/projects/{project.id}",
            {"name": "renamed"},
            owner_sentence,
            "Project not found",
        ),
        (
            "post",
            f"/projects/{project.id}/members",
            {"user_id": str(uuid.uuid4()), "role": "viewer"},
            owner_sentence,
            "Project not found",
        ),
        (
            "put",
            f"/reports/{report.id}",
            {"updated_at": datetime(2020, 1, 1, tzinfo=UTC).isoformat(), "name": "x"},
            editor_sentence,
            "Report not found",
        ),
    ]


def test_routes_answer_403_for_a_viewer_and_404_for_a_stranger(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    report = report_service.create_report(
        db, editor_access(project, owner, OWNER), "R", ""
    )
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    stranger = add_user(db)
    client = TestClient(app)
    trace = WriteTrace(project)

    authenticate_as(app, viewer)
    with trace:
        for method, url, body, sentence, _ in _route_calls(project, report):
            res = getattr(client, method)(url, json=body)
            assert res.status_code == 403, url
            assert res.json()["detail"] == sentence
    assert trace.statements == []
    assert not trace.files_changed

    authenticate_as(app, stranger)
    with caplog.at_level("INFO", logger=AUDIT_LOGGER):
        for method, url, body, _, not_found in _route_calls(project, report):
            res = getattr(client, method)(url, json=body)
            assert res.status_code == 404, url
            assert res.json()["detail"] == not_found
    assert not [r for r in caplog.records if r.message == "admin.override"]


def test_a_stranger_gets_404_on_every_read_and_leaves_no_audit_line(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    report = report_service.create_report(
        db, editor_access(project, owner, OWNER), "R", ""
    )
    session = mint_turn(db, owner, project)
    run = add_run(db, project=project)
    authenticate_as(app, add_user(db))
    client = TestClient(app)

    with caplog.at_level("INFO", logger=AUDIT_LOGGER):
        for url in (
            f"/projects/{project.id}",
            f"/reports/{report.id}",
            f"/runs/{run.id}",
            f"/agent/sessions/{session.id}",
        ):
            assert client.get(url).status_code == 404, url
    assert not [r for r in caplog.records if r.message == "admin.override"]


def test_an_admin_non_member_reads_a_closed_project_with_one_audit_line(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    project = add_project(db, add_user(db))
    authenticate_as(app, admin_user(db))

    with caplog.at_level("INFO", logger=AUDIT_LOGGER):
        res = TestClient(app).get(f"/projects/{project.id}")

    assert res.status_code == 200
    assert len([r for r in caplog.records if r.message == "admin.override"]) == 1
