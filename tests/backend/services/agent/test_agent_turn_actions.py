"""`turn_actions`: what a turn's tools do to the session's project, over the turn's
own `Access`. Each action reproduces the result of the back-channel route it was
lifted from, and every write refuses a viewer."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend import jobs
from pypsa_app.backend.database import db_now
from pypsa_app.backend.errors import ForbiddenError, NotFoundError, UnprocessableError
from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    Job,
    MonitorKind,
    MonitorState,
    Project,
    ProjectRole,
    Report,
    Run,
    RunStatus,
    User,
)
from pypsa_app.backend.schemas.project import WorkflowStatusResponse
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.reports import document
from pypsa_app.backend.services.runs import callback
from pypsa_app.backend.services.study.submit import Submitted
from tests.support.agent_monitors import add_run, add_session
from tests.support.callbacks import RecordingSender
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.services.runs.callback import PendingCallback


class _Turn:
    """A session in a project, with an editor's and a viewer's Access to it."""

    def __init__(self, db: Session) -> None:
        self.user: User = add_user(db)
        self.project: Project = add_project(db, self.user)
        self.session: AgentSession = add_session(db, self.user, self.project)
        self.access: Access = editor_access(self.project, self.user)
        self.viewer: Access = editor_access(self.project, self.user, ProjectRole.VIEWER)


@pytest.fixture
def turn(engine_db: Session) -> _Turn:
    return _Turn(engine_db)


@pytest.fixture
def data_dir(tmp_path: Path) -> None:
    settings_override(mode="server", data_dir=str(tmp_path))


def _monitors(db: Session, turn: _Turn) -> list[AgentMonitor]:
    db.expire_all()
    return list(db.query(AgentMonitor).filter_by(session_id=turn.session.id))


# session_live_run


def test_live_run_is_empty_when_idle(engine_db: Session, turn: _Turn) -> None:
    live = turn_actions.session_live_run(engine_db, turn.session)

    assert live.model_dump() == {
        "run_id": None,
        "status": None,
        "name": None,
        "cancellable": False,
    }


def test_live_run_reports_the_sessions_own_dispatch_as_cancellable(
    engine_db: Session, turn: _Turn
) -> None:
    run = add_run(
        engine_db, project=turn.project, status=RunStatus.RUNNING, configfile="a.yaml"
    )
    run.agent_session_id = turn.session.id
    engine_db.commit()

    live = turn_actions.session_live_run(engine_db, turn.session)

    assert live.run_id == run.id
    assert live.status == "RUNNING"
    assert live.cancellable is True


def test_live_run_reports_a_foreign_run_as_not_cancellable(
    engine_db: Session, turn: _Turn
) -> None:
    run = add_run(engine_db, project=turn.project, status=RunStatus.QUEUED)

    live = turn_actions.session_live_run(engine_db, turn.session)

    assert live.run_id == run.id
    assert live.cancellable is False


# session_run_view


def test_run_view_reads_the_row_and_allows_a_viewer(
    engine_db: Session, turn: _Turn
) -> None:
    run = add_run(
        engine_db,
        project=turn.project,
        status=RunStatus.RUNNING,
        exit_code=None,
        configfile="config/a.yaml",
    )

    view = turn_actions.session_run_view(
        engine_db, turn.viewer, turn.session, run.id, log_lines=0
    )

    assert view.run_id == run.id
    assert view.status == "RUNNING"
    assert view.configfile == "config/a.yaml"
    assert view.cancelling is False


def test_run_view_of_another_project_is_not_found(
    engine_db: Session, turn: _Turn
) -> None:
    other = add_project(engine_db, turn.user, name="other")
    run = add_run(engine_db, project=other)

    with pytest.raises(NotFoundError):
        turn_actions.session_run_view(
            engine_db, turn.access, turn.session, run.id, log_lines=0
        )
    with pytest.raises(NotFoundError):
        turn_actions.session_run_view(
            engine_db, turn.access, turn.session, uuid.uuid4(), log_lines=0
        )


# cancel_session_run_action


@pytest.fixture
def followups(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The inline stop and callback the action runs, recorded."""
    calls: list[str] = []

    async def _stop(run_id: uuid.UUID) -> None:
        calls.append(f"stop {run_id}")

    class _OrderedSender(RecordingSender):
        async def send_async(self, pending: PendingCallback) -> None:
            calls.append("callback")
            await super().send_async(pending)

    callback.sender.install(_OrderedSender())
    monkeypatch.setattr(turn_actions.control, "stop_job", _stop)
    return calls


def _own_run(db: Session, turn: _Turn, status: RunStatus = RunStatus.QUEUED) -> Run:
    run = add_run(db, project=turn.project, status=status, exit_code=None)
    run.agent_session_id = turn.session.id
    db.commit()
    return run


async def test_cancel_settles_an_unheld_run_and_runs_the_followup_inline(
    engine_db: Session, turn: _Turn, followups: list[str]
) -> None:
    run = _own_run(engine_db, turn)
    run.callback_url = "https://example.invalid/hook"
    engine_db.commit()

    result = await turn_actions.cancel_session_run_action(
        engine_db, turn.access, turn.session, run.id
    )

    assert (result.cancelled, result.cancelling) == (True, False)
    assert result.status == RunStatus.CANCELLED
    assert followups == [f"stop {run.id}", "callback"]


async def test_cancel_only_flags_a_run_a_worker_holds(
    engine_db: Session, turn: _Turn, followups: list[str]
) -> None:
    run = _own_run(engine_db, turn, RunStatus.RUNNING)
    job = jobs.enqueue(engine_db, "run", run.id, group_key=f"project:{turn.project.id}")
    engine_db.commit()
    engine_db.query(Job).filter_by(id=job.id).update(
        {"claimed_by": uuid.uuid4(), "lease_until": db_now(jobs.LEASE["run"])}
    )
    engine_db.commit()

    result = await turn_actions.cancel_session_run_action(
        engine_db, turn.access, turn.session, run.id
    )

    assert (result.cancelled, result.cancelling) == (True, True)
    assert result.status == RunStatus.RUNNING
    assert followups == []


async def test_cancel_of_a_settled_run_reports_not_cancelled(
    engine_db: Session, turn: _Turn, followups: list[str]
) -> None:
    run = _own_run(engine_db, turn, RunStatus.COMPLETED)

    result = await turn_actions.cancel_session_run_action(
        engine_db, turn.access, turn.session, run.id
    )

    assert (result.cancelled, result.cancelling) == (False, False)
    assert followups == []


async def test_cancel_refuses_a_run_the_session_did_not_dispatch(
    engine_db: Session, turn: _Turn
) -> None:
    run = add_run(engine_db, project=turn.project, status=RunStatus.RUNNING)

    with pytest.raises(ForbiddenError):
        await turn_actions.cancel_session_run_action(
            engine_db, turn.access, turn.session, run.id
        )


async def test_cancel_refuses_a_viewer(engine_db: Session, turn: _Turn) -> None:
    run = _own_run(engine_db, turn)

    with pytest.raises(ForbiddenError):
        await turn_actions.cancel_session_run_action(
            engine_db, turn.viewer, turn.session, run.id
        )

    engine_db.expire_all()
    assert engine_db.get(Run, run.id).status == RunStatus.QUEUED


# arm_session_monitor


def test_arm_monitor_watches_a_project_run(engine_db: Session, turn: _Turn) -> None:
    run = add_run(engine_db, project=turn.project, status=RunStatus.RUNNING)

    response = turn_actions.arm_session_monitor(
        engine_db, turn.access, turn.session, subject_id=run.id, timeout=None
    )

    assert response.kind == "run"
    assert response.subject_id == run.id
    assert response.state == "armed"
    assert response.run_status == "RUNNING"
    (monitor,) = _monitors(engine_db, turn)
    assert monitor.deadline is None


def test_arm_monitor_gives_a_clone_its_deadline_and_honours_a_timeout(
    engine_db: Session, turn: _Turn
) -> None:
    response = turn_actions.arm_session_monitor(
        engine_db,
        turn.access,
        turn.session,
        subject_id=turn.project.id,
        timeout=60,
    )

    assert response.kind == "clone"
    (monitor,) = _monitors(engine_db, turn)
    assert monitor.kind == MonitorKind.CLONE
    assert monitor.state == MonitorState.ARMED
    assert monitor.deadline is not None
    assert (monitor.deadline - monitor.created_at).total_seconds() == pytest.approx(
        60, abs=5
    )


def test_arm_monitor_refuses_a_viewer(engine_db: Session, turn: _Turn) -> None:
    run = add_run(engine_db, project=turn.project, status=RunStatus.RUNNING)

    with pytest.raises(ForbiddenError):
        turn_actions.arm_session_monitor(
            engine_db, turn.viewer, turn.session, subject_id=run.id, timeout=None
        )

    assert _monitors(engine_db, turn) == []


# clone_session_workflow


async def test_clone_queues_the_clone_and_arms_its_monitor(
    engine_db: Session, turn: _Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[Any, ...]] = []

    async def fake_clone(db, access, workflow, ref):
        seen.append((access, workflow, ref))
        return WorkflowStatusResponse(status="cloning")

    monkeypatch.setattr(turn_actions, "clone_project_workflow", fake_clone)

    response = await turn_actions.clone_session_workflow(
        engine_db, turn.access, turn.session, workflow="https://x/y", ref="main"
    )

    assert seen == [(turn.access, "https://x/y", "main")]
    (monitor,) = _monitors(engine_db, turn)
    assert response.monitor_id == monitor.id
    assert (monitor.kind, monitor.subject_id, monitor.name) == (
        MonitorKind.CLONE,
        turn.project.id,
        "workflow clone",
    )


async def test_clone_refuses_a_viewer(engine_db: Session, turn: _Turn) -> None:
    with pytest.raises(ForbiddenError):
        await turn_actions.clone_session_workflow(
            engine_db, turn.viewer, turn.session, workflow=None, ref=None
        )

    assert _monitors(engine_db, turn) == []


# start_session_run


async def test_start_run_dispatches_in_the_project_and_arms_its_monitor(
    engine_db: Session, turn: _Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = uuid.uuid4()
    targets: list[Any] = []

    def fake_resolve(db, *, access, backend_name):
        targets.append((access.user, access.project, backend_name))
        return "backend-row", "workflow-url"

    captured: list[Any] = []

    async def dispatch(db, *, access, backend, params):
        captured.append((access, backend, params))
        return SimpleNamespace(id=run_id, status=RunStatus.QUEUED)

    monkeypatch.setattr(turn_actions, "resolve_run_target", fake_resolve)
    monkeypatch.setattr(turn_actions, "dispatch_run", dispatch)

    response = await turn_actions.start_session_run(
        engine_db,
        turn.access,
        turn.session,
        configfile="config/a.yaml",
        targets=["results/n.nc"],
        snakemake_args=["--cores", "4"],
        pull=["results/"],
        backend="zecm",
    )

    assert targets == [(turn.user, turn.project, "zecm")]
    ((access, backend, run_params),) = captured
    assert (access, backend) == (turn.access, "backend-row")
    assert run_params.workflow == "workflow-url"
    assert run_params.configfile == "config/a.yaml"
    assert run_params.snakemake_args == ["--cores", "4", "--", "results/n.nc"]
    assert run_params.pull == ["results/"]
    assert run_params.agent_session_id == turn.session.id
    (monitor,) = _monitors(engine_db, turn)
    assert (response.run_id, response.status, response.name) == (
        run_id,
        RunStatus.QUEUED,
        "config/a.yaml",
    )
    assert response.monitor_id == monitor.id
    assert (monitor.kind, monitor.subject_id) == (MonitorKind.RUN, run_id)


async def test_start_run_without_targets_or_args_passes_none(
    engine_db: Session, turn: _Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[Any] = []

    async def dispatch(db, *, access, backend, params):
        captured.append(params)
        return SimpleNamespace(id=uuid.uuid4(), status=RunStatus.QUEUED)

    monkeypatch.setattr(turn_actions, "resolve_run_target", lambda *a, **k: ("b", "w"))
    monkeypatch.setattr(turn_actions, "dispatch_run", dispatch)

    await turn_actions.start_session_run(
        engine_db,
        turn.access,
        turn.session,
        configfile="a.yaml",
        targets=None,
        snakemake_args=None,
        pull=None,
        backend=None,
    )

    assert captured[0].snakemake_args is None


async def test_start_run_refuses_a_viewer(engine_db: Session, turn: _Turn) -> None:
    with pytest.raises(ForbiddenError):
        await turn_actions.start_session_run(
            engine_db,
            turn.viewer,
            turn.session,
            configfile="a.yaml",
            targets=None,
            snakemake_args=None,
            pull=None,
            backend=None,
        )

    assert _monitors(engine_db, turn) == []


# submit_session_bundle


async def test_submit_bundle_dispatches_and_arms_its_monitor(
    engine_db: Session, turn: _Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = uuid.uuid4()
    picked: list[Any] = []

    async def fake_submit(db, access, session, backend, *, require_review):
        picked.append((access, session.id, backend))
        run = SimpleNamespace(
            id=run_id, status=RunStatus.QUEUED, configfile="config/b.yaml"
        )
        spec = SimpleNamespace(targets=["results/n.nc"])
        return Submitted(run=run, spec=spec, ordinal=3)

    monkeypatch.setattr(turn_actions, "get_user_backends", lambda user, db: ["b1"])
    monkeypatch.setattr(
        turn_actions, "select_backend", lambda available, *, name: f"{available}/{name}"
    )
    monkeypatch.setattr(turn_actions, "submit_bundle", fake_submit)

    response = await turn_actions.submit_session_bundle(
        engine_db,
        turn.access,
        turn.session,
        backend="local",
        require_review=False,
    )

    assert picked == [(turn.access, turn.session.id, "['b1']/local")]
    assert response.run_id == run_id
    assert response.name == "bundle-o3"
    assert response.configfile == "config/b.yaml"
    assert response.targets == ["results/n.nc"]
    (monitor,) = _monitors(engine_db, turn)
    assert response.monitor_id == monitor.id
    assert (monitor.kind, monitor.subject_id, monitor.name) == (
        MonitorKind.RUN,
        run_id,
        "bundle-o3",
    )


async def test_submit_bundle_refuses_a_viewer(engine_db: Session, turn: _Turn) -> None:
    with pytest.raises(ForbiddenError):
        await turn_actions.submit_session_bundle(
            engine_db,
            turn.viewer,
            turn.session,
            backend=None,
            require_review=False,
        )

    assert _monitors(engine_db, turn) == []


# report read, save and edit


def _report(db: Session, turn: _Turn, markdown: str = "") -> Report:
    created = document.create_report(db, turn.access, "Doc", markdown)
    return db.get(Report, created.id)


def test_report_actions_read_save_and_edit_the_addressed_report(
    engine_db: Session, turn: _Turn, data_dir: None
) -> None:
    report = _report(engine_db, turn, "# A\nbody")

    read = turn_actions.read_report_action(engine_db, turn.access, "doc", None)
    assert (read.report_id, read.slug, read.markdown) == (
        report.id,
        "doc",
        "# A\nbody",
    )

    saved = turn_actions.save_report_action(
        engine_db, turn.access, None, report.id, expected=read.updated_at, markdown="x"
    )
    assert saved.report_id == report.id

    edited = turn_actions.edit_report_action(
        engine_db, turn.access, "doc", None, "x", "changed"
    )
    assert edited.markdown == "changed"


def test_target_report_prefers_the_slug_over_the_focused_report(
    engine_db: Session, turn: _Turn, data_dir: None
) -> None:
    focused = _report(engine_db, turn)
    other = document.create_report(engine_db, turn.access, "Other", "")

    assert (
        turn_actions.target_report(engine_db, turn.access, "other", focused.id).id
        == other.id
    )
    assert (
        turn_actions.target_report(engine_db, turn.access, None, focused.id).id
        == focused.id
    )


def test_target_report_with_none_focused_lists_the_candidates(
    engine_db: Session, turn: _Turn, data_dir: None
) -> None:
    _report(engine_db, turn)

    for focused in (None, uuid.uuid4()):
        with pytest.raises(turn_actions.NoReportTargetError) as error:
            turn_actions.target_report(engine_db, turn.access, None, focused)
        assert "doc (Doc)" in error.value.detail
        assert "name one with the report argument" in error.value.detail
        assert error.value.body()["candidates"] == [{"slug": "doc", "name": "Doc"}]


def test_a_stale_report_save_conflicts_with_the_current_report(
    engine_db: Session, turn: _Turn, data_dir: None
) -> None:
    _report(engine_db, turn, "one")

    with pytest.raises(document.ReportConflictError) as conflict:
        turn_actions.save_report_action(
            engine_db, turn.access, "doc", None, expected=None, markdown="two"
        )

    body = conflict.value.body()
    assert body["code"] == "report_conflict"
    assert body["report"]["markdown"] == "one"


def test_an_over_limit_edit_leaves_the_report_unchanged(
    engine_db: Session, turn: _Turn, data_dir: None
) -> None:
    report = _report(engine_db, turn, "keep")
    too_long = "x" * (document.REPORT_TEXT_MAX + 1)
    with pytest.raises(UnprocessableError):
        turn_actions.edit_report_action(
            engine_db, turn.access, "doc", None, "keep", too_long
        )
    assert report.markdown == "keep"


def test_an_empty_old_string_fills_an_empty_report(
    engine_db: Session, turn: _Turn, data_dir: None
) -> None:
    _report(engine_db, turn)

    edited = turn_actions.edit_report_action(
        engine_db, turn.access, "doc", None, "", "first"
    )

    assert edited.markdown == "first"


def test_a_viewer_reads_the_report_but_cannot_write_it(
    engine_db: Session, turn: _Turn, data_dir: None
) -> None:
    report = _report(engine_db, turn, "shared")
    read = turn_actions.read_report_action(engine_db, turn.viewer, "doc", None)
    assert read.markdown == "shared"
    with pytest.raises(ForbiddenError):
        turn_actions.save_report_action(
            engine_db,
            turn.viewer,
            "doc",
            None,
            expected=report.updated_at,
            markdown="x",
        )
    with pytest.raises(ForbiddenError):
        turn_actions.edit_report_action(engine_db, turn.viewer, "doc", None, "", "x")


# argument limits


@pytest.mark.parametrize("timeout", [0, 7201])
def test_arm_monitor_refuses_a_timeout_out_of_range(
    engine_db: Session, turn: _Turn, timeout: int
) -> None:
    with pytest.raises(UnprocessableError, match="timeout"):
        turn_actions.arm_session_monitor(
            engine_db,
            turn.access,
            turn.session,
            subject_id=uuid.uuid4(),
            timeout=timeout,
        )

    assert _monitors(engine_db, turn) == []


@pytest.mark.parametrize("configfile", ["", "x" * 513])
async def test_start_run_refuses_a_configfile_out_of_range(
    engine_db: Session, turn: _Turn, configfile: str
) -> None:
    with pytest.raises(UnprocessableError, match="configfile"):
        await turn_actions.start_session_run(
            engine_db,
            turn.access,
            turn.session,
            configfile=configfile,
            targets=None,
            snakemake_args=None,
            pull=None,
            backend=None,
        )


@pytest.mark.parametrize("name", ["", "x" * 256])
def test_create_report_rejects_a_name_outside_one_to_255_characters(
    engine_db: Session, turn: _Turn, data_dir: None, name: str
) -> None:
    with pytest.raises(UnprocessableError):
        turn_actions.create_report_action(engine_db, turn.access, name)
