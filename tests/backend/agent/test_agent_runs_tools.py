"""Run tools dispatch, watch, cancel and clone through the session's services."""

import uuid

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.agent import runs_tools
from pypsa_app.backend.agent.calls import workflow_not_ready
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import Project, Run
from pypsa_app.backend.schemas.agent import MonitorResponse
from pypsa_app.backend.schemas.turn import ArmedMonitor, MonitorContext
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.results import (
    AgentRunCancelResponse,
    AgentRunCreatedResponse,
    AgentRunStatusResponse,
    AgentWorkflowClonedResponse,
)
from pypsa_app.backend.services.projects.workflow import WorkflowReadyError
from pypsa_app.backend.workdir.paths import WorkflowNotReadyError
from tests.support.agent import (
    EXEC_TOOLS,
    run_context,
    tool_names,
)
from tests.support.agent_monitors import add_run
from tests.support.agent_services import (
    STARTED,
    Stub,
    stub_service,
    stub_workflow,
)
from tests.support.networks import stamp_run_record

RUN_ID = "11111111-2222-3333-4444-555555555555"
MONITOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")


def _run_view(run_id: str, **fields: object) -> AgentRunStatusResponse:
    return AgentRunStatusResponse(
        run_id=uuid.UUID(run_id),
        cancelling=False,
        dispatched_by_session=True,
        **{"status": "RUNNING", **fields},
    )


def _monitor(
    kind: str = "run", name: str = "config.yaml", subject: uuid.UUID | None = None
) -> MonitorResponse:
    return MonitorResponse(
        id=MONITOR_ID,
        kind=kind,
        subject_id=subject or uuid.uuid4(),
        name=name,
        state="armed",
        started_at=STARTED,
    )


def _cloned() -> AgentWorkflowClonedResponse:
    return AgentWorkflowClonedResponse(monitor_id=MONITOR_ID)


@pytest.fixture(autouse=True)
def board_run(engine_db: Session, deps: TurnDeps, project_row: Project) -> Run:
    """The project's run behind `RUN_ID`, so its board reads empty."""
    return add_run(engine_db, project=project_row, run_id=uuid.UUID(RUN_ID))


def _view(monkeypatch: pytest.MonkeyPatch, **fields: object) -> Stub:
    """Serve `session_run_view` as the run of whichever id it is asked for."""
    stub = Stub()

    def serve(*args: object, **kwargs: object) -> AgentRunStatusResponse:
        stub.calls.append((args, kwargs))
        return _run_view(str(args[3]), **fields)

    monkeypatch.setattr(turn_actions, "session_run_view", serve)
    return stub


def _arm(deps: TurnDeps, *run_ids: str) -> None:
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id=f"mon-{i}",
                kind="run",
                subject_id=run_id,
                name=f"config-{i}.yaml",
                started_at="2026-01-01T00:00:00",
            )
            for i, run_id in enumerate(run_ids)
        ]
    )


async def test_run_config_dispatches_and_returns_reference(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = RUN_ID
    dispatch = stub_service(
        monkeypatch,
        turn_actions,
        "start_session_run",
        returns=AgentRunCreatedResponse(
            run_id=uuid.UUID(run_id),
            status="queued",
            name="run-x",
            monitor_id=MONITOR_ID,
        ),
    )

    result = await runs_tools.run_config(
        run_context(deps),
        configfile="config.yaml",
        targets=["all"],
        extra_args=["-p"],
    )

    assert dispatch.called
    assert dispatch.kwargs == {
        "configfile": "config.yaml",
        "targets": ["all"],
        "snakemake_args": ["-p"],
        "pull": None,
        "backend": None,
    }
    assert {k: v for k, v in result.items() if k != "ref"} == {
        "run_id": run_id,
        "status": "queued",
        "name": "run-x",
        "monitor_id": str(MONITOR_ID),
    }
    assert deps.halt == f"monitor {MONITOR_ID} armed on run run-x"


async def test_run_config_surfaces_an_unexpected_exception(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, turn_actions, "start_session_run", raises=OSError("boom"))

    result = await runs_tools.run_config(run_context(deps), configfile="config.yaml")

    assert result == {"error": "run failed: boom"}
    assert deps.halt is None


@pytest.mark.parametrize(
    ("extra_args", "flag"),
    [(["--unlock"], "--unlock"), (["--profile", "p"], "--profile")],
)
async def test_run_config_refuses_listed_flag_before_dispatch(
    deps: TurnDeps,
    monkeypatch: pytest.MonkeyPatch,
    extra_args: list[str],
    flag: str,
) -> None:
    dispatch = stub_service(monkeypatch, turn_actions, "start_session_run")

    result = await runs_tools.run_config(
        run_context(deps), configfile="config.yaml", extra_args=extra_args
    )

    assert flag in result["error"]
    assert not dispatch.called


async def test_run_config_dispatches_targets_and_args_without_exec(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    dispatch = stub_service(
        monkeypatch,
        turn_actions,
        "start_session_run",
        returns=AgentRunCreatedResponse(
            run_id=uuid.uuid4(), status="queued", name="run-x", monitor_id=MONITOR_ID
        ),
    )
    deps.exec = None

    result = await runs_tools.run_config(
        run_context(deps),
        configfile="config.yaml",
        targets=["all"],
        extra_args=["--cores", "2"],
    )

    assert dispatch.kwargs["targets"] == ["all"]
    assert dispatch.kwargs["snakemake_args"] == ["--cores", "2"]
    assert result["name"] == "run-x"


async def test_get_run_status_passes_through_fields(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = RUN_ID
    view = stub_service(
        monkeypatch,
        turn_actions,
        "session_run_view",
        returns=_run_view(
            run_id,
            status="running",
            jobs_finished=2,
            total_job_count=10,
            failed_jobs=[
                {"snakemake_job_id": 4, "rule": "r", "traceback": "Traceback"}
            ],
        ),
    )

    result = await runs_tools.get_run_status(run_context(deps), run_id)

    assert view.args[3] == uuid.UUID(run_id)
    assert view.kwargs == {"log_lines": 0, "job": None}
    assert result["status"] == "running"
    assert result["jobs_finished"] == 2
    assert result["total_job_count"] == 10
    assert result["failed_jobs"][0]["snakemake_job_id"] == 4
    assert result["failed_jobs"][0]["traceback"] == "Traceback"


async def test_get_run_status_lists_the_runs_board(
    engine_db: Session,
    deps: TurnDeps,
    project_row: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pypsa_app.backend.models import BoardEntry
    from pypsa_app.backend.services.boards.merge import fingerprint
    from pypsa_app.backend.services.charts.definition import parse_definition

    run_id = RUN_ID
    _view(monkeypatch)
    definition = parse_definition(
        {"source": "grid", "query": {}, "files": ["cutouts/wind.nc"]}
    )
    row = BoardEntry(
        project_id=project_row.id,
        scope_kind="run",
        scope_id=run_id,
        position=0,
        origin="asked",
        definition=definition.model_dump(mode="json"),
        fingerprint=fingerprint(definition),
    )
    engine_db.add(row)
    engine_db.commit()

    result = await runs_tools.get_run_status(run_context(deps), run_id)

    assert result["board"] == [
        {"entry_id": str(row.id), "title": "Grid", "origin": "asked"}
    ]


async def test_get_run_status_lists_the_compare_members_and_board(
    deps: TurnDeps,
    project_row: Project,
    board_run: Run,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _view(monkeypatch, status="COMPLETED")
    for i in range(2):
        stamp_run_record(project_row, board_run, f"m{i}.nc", name=f"m{i}")

    result = await runs_tools.get_run_status(run_context(deps), RUN_ID)

    members = result["compare"]["members"]
    assert [m["label"] for m in members] == ["m0", "m1"]
    assert all(m["scenario"] is None and m["horizon"] is None for m in members)
    assert [f["title"] for f in result["compare"]["board"]]


async def test_get_run_status_of_a_live_run_has_no_compare_section(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _view(monkeypatch, status="RUNNING")

    result = await runs_tools.get_run_status(run_context(deps), RUN_ID)

    assert "compare" not in result


async def test_get_run_status_fails_when_the_board_read_fails(
    engine_db: Session, deps: TurnDeps, board_run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    _view(monkeypatch)
    # The run is gone by the time its board is read.
    engine_db.delete(board_run)
    engine_db.commit()

    result = await runs_tools.get_run_status(run_context(deps), RUN_ID)

    assert "not found" in result["error"]
    assert "board" not in result


async def test_get_run_status_monitored_and_running_halts(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A monitored running run halts instead of reporting, so the model won't poll."""
    run_id = RUN_ID
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="run",
                subject_id=run_id,
                name="config.yaml",
                started_at=STARTED,
            )
        ]
    )
    _view(monkeypatch, status="RUNNING")

    await runs_tools.get_run_status(run_context(deps), run_id)
    await runs_tools.get_run_status(run_context(deps), run_id)

    assert deps.halt == "monitor mon-1 armed on run config.yaml"


async def test_get_run_status_first_watched_read_is_free_then_halts(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = RUN_ID
    _arm(deps, run_id)
    _view(monkeypatch, status="RUNNING")

    first = await runs_tools.get_run_status(run_context(deps), run_id)

    assert deps.halt is None
    assert first["hint"] == (
        "the run is still going; act on this now, a second read of it ends the turn"
    )

    await runs_tools.get_run_status(run_context(deps), run_id)

    assert deps.halt == "monitor mon-0 armed on run config-0.yaml"


async def test_get_run_status_each_watched_run_gets_one_free_read(
    engine_db: Session,
    deps: TurnDeps,
    project_row: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a = RUN_ID
    b = "66666666-2222-3333-4444-555555555555"
    add_run(engine_db, project=project_row, run_id=uuid.UUID(b))
    _arm(deps, a, b)
    _view(monkeypatch, status="RUNNING")

    await runs_tools.get_run_status(run_context(deps), a)
    await runs_tools.get_run_status(run_context(deps), b)

    assert deps.halt is None
    assert deps.run_reads == {a, b}


async def test_get_run_status_forwards_log_lines(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = RUN_ID
    view = _view(monkeypatch, status="FAILED")

    await runs_tools.get_run_status(run_context(deps), run_id, log_lines=40)

    assert view.kwargs == {"log_lines": 40, "job": None}


async def test_get_run_status_forwards_job(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    view = _view(monkeypatch, status="FAILED")

    await runs_tools.get_run_status(run_context(deps), RUN_ID, job=7)

    assert view.kwargs == {"log_lines": 0, "job": 7}


async def test_get_run_status_noncanonical_id_still_matches_the_monitor(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The match keys off the run's own id, so a differently-cased id still halts."""
    run_id = RUN_ID
    noncanonical = run_id.upper()
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="run",
                subject_id=run_id,
                name="config.yaml",
                started_at=STARTED,
            )
        ]
    )
    _view(monkeypatch, status="RUNNING")

    await runs_tools.get_run_status(run_context(deps), noncanonical)
    await runs_tools.get_run_status(run_context(deps), noncanonical)

    assert deps.halt == "monitor mon-1 armed on run config.yaml"


async def test_get_run_status_unmonitored_and_running_hints_without_halting(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unmonitored running run stays reportable and points at monitor()."""
    run_id = RUN_ID
    _view(monkeypatch, status="RUNNING", error=None)

    result = await runs_tools.get_run_status(run_context(deps), run_id)

    assert deps.halt is None
    assert result["hint"] == f"call monitor({run_id}) to be woken when it settles"


async def test_get_run_status_passive_never_halts_or_points_at_monitor(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A subagent's read of a monitored running run neither halts nor hints."""
    run_id = RUN_ID
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="run",
                subject_id=run_id,
                name="config.yaml",
                started_at=STARTED,
            )
        ]
    )
    _view(monkeypatch, status="RUNNING")

    result = await runs_tools.get_run_status_impl(deps, run_id, passive=True)

    assert deps.halt is None
    assert "monitor" not in result["hint"]


async def test_get_run_status_terminal_neither_halts_nor_hints(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = RUN_ID
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="run",
                subject_id=run_id,
                name="config.yaml",
                started_at=STARTED,
            )
        ]
    )
    _view(monkeypatch, status="COMPLETED")

    result = await runs_tools.get_run_status(run_context(deps), run_id)

    assert deps.halt is None
    assert "hint" not in result


async def test_get_run_status_surfaces_404_as_readable_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = RUN_ID
    stub_service(
        monkeypatch,
        turn_actions,
        "session_run_view",
        raises=NotFoundError("Run not found."),
    )

    result = await runs_tools.get_run_status(run_context(deps), run_id)

    assert "error" in result
    assert "not found" in result["error"].lower()


async def test_get_run_status_with_a_bad_run_id_is_an_error(deps: TurnDeps) -> None:
    result = await runs_tools.get_run_status(run_context(deps), "not-a-uuid")

    assert "run_id" in result["error"]


async def test_monitor_arms_the_subject_with_its_timeout_and_halts(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    subject = uuid.uuid4()
    arm = stub_service(
        monkeypatch,
        turn_actions,
        "arm_session_monitor",
        returns=_monitor(subject=subject),
    )

    result = await runs_tools.monitor(run_context(deps), str(subject), timeout=600)

    assert arm.kwargs == {"subject_id": subject, "timeout": 600}
    assert result["id"] == str(MONITOR_ID)
    assert deps.halt == f"monitor {MONITOR_ID} armed on run config.yaml"


async def test_monitor_omits_timeout_by_default(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    subject = uuid.uuid4()
    arm = stub_service(
        monkeypatch,
        turn_actions,
        "arm_session_monitor",
        returns=_monitor("clone", "workflow clone", subject),
    )

    await runs_tools.monitor(run_context(deps), str(subject))

    assert arm.kwargs == {"subject_id": subject, "timeout": None}


async def test_monitor_surfaces_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "arm_session_monitor",
        raises=NotFoundError("Run not found."),
    )

    result = await runs_tools.monitor(run_context(deps), str(uuid.uuid4()))

    assert result == {"error": "Run not found."}
    assert deps.halt is None


async def test_monitor_with_a_bad_subject_id_is_an_error(deps: TurnDeps) -> None:
    result = await runs_tools.monitor(run_context(deps), "unknown-1")

    assert "subject_id" in result["error"]
    assert deps.halt is None


async def test_clone_workflow_dispatches_and_returns_pending(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A successful dispatch keeps the turn alive while the armed monitor waits."""
    clone = stub_service(
        monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned()
    )

    result = await runs_tools.clone_workflow(
        run_context(deps), url="http://repo", ref="main"
    )

    assert clone.kwargs == {"workflow": "http://repo", "ref": "main"}
    assert result == {
        "status": "cloning",
        "monitor_id": str(MONITOR_ID),
    }
    assert deps.halt is None
    assert "clone_workflow" in await tool_names(deps)
    assert deps.monitors is not None
    armed = deps.monitors.armed
    assert [(m.id, m.kind, m.name) for m in armed] == [
        (str(MONITOR_ID), "clone", "workflow clone")
    ]


async def test_clone_dispatch_arms_the_checkout_gate_same_turn(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The armed monitor is recorded on the turn, so a checkout tool halts on it."""
    stub_service(monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned())
    stub_workflow(monkeypatch, status="cloning")

    await runs_tools.clone_workflow(run_context(deps), url="http://repo")
    result = await workflow_not_ready(deps)

    assert "error" in result
    assert deps.halt == f"monitor {MONITOR_ID} armed on the workflow clone"


async def test_clone_workflow_pending_hides_every_tool(deps: TurnDeps) -> None:
    """After a halt on the pending clone the next model request carries no tools."""
    deps.halt = f"monitor {MONITOR_ID} armed on the workflow clone"

    names = await tool_names(deps)

    assert names == set()


async def test_clone_workflow_repeat_reports_ready(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        raises=WorkflowReadyError(),
    )

    result = await runs_tools.clone_workflow(run_context(deps))

    assert result["status"] == "ready"
    assert "error" not in result
    assert deps.halt is None
    assert "clone_workflow" in await tool_names(deps)


async def test_clone_workflow_already_in_progress_halts_on_the_armed_monitor(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clone already running defers to workflow_not_ready and halts on its monitor."""
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="clone",
                subject_id="project-1",
                name="workflow clone",
                started_at=STARTED,
            )
        ]
    )
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        raises=WorkflowNotReadyError(),
    )
    stub_workflow(monkeypatch, status="cloning")

    result = await runs_tools.clone_workflow(run_context(deps), url="http://other")

    assert "error" in result
    assert result.get("status") != "ready"
    assert deps.halt == "monitor mon-1 armed on the workflow clone"


async def test_clone_workflow_already_in_progress_then_landed_says_retry(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clone landing between the refusal and the follow-up read says to retry."""
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        raises=WorkflowNotReadyError(),
    )
    stub_workflow(monkeypatch, status="ready")

    result = await runs_tools.clone_workflow(run_context(deps), url="http://other")

    assert result == {"error": "workflow clone just landed, retry the call"}
    assert deps.halt is None


async def test_clone_workflow_surfaces_refusal(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        raises=ConflictError("a clone is already running"),
    )

    result = await runs_tools.clone_workflow(run_context(deps), url="http://repo")

    assert result == {"error": "a clone is already running"}


async def test_clone_workflow_422_returns_the_detail_as_an_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        raises=UnprocessableError("workflow must be an http(s) git URL"),
    )

    result = await runs_tools.clone_workflow(run_context(deps), url="bad")

    assert result == {"error": "workflow must be an http(s) git URL"}


async def test_clone_workflow_model_is_the_workflow(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = stub_service(
        monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned()
    )

    result = await runs_tools.clone_workflow(run_context(deps), model="pypsa-eur")

    assert clone.kwargs == {"workflow": "pypsa-eur", "ref": None}
    assert result == {
        "status": "cloning",
        "monitor_id": str(MONITOR_ID),
    }


async def test_clone_workflow_url_is_the_workflow(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = stub_service(
        monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned()
    )

    result = await runs_tools.clone_workflow(
        run_context(deps), url="http://repo", ref="main"
    )

    assert clone.kwargs == {"workflow": "http://repo", "ref": "main"}
    assert result == {
        "status": "cloning",
        "monitor_id": str(MONITOR_ID),
    }


async def test_clone_workflow_model_and_url_both_set_errors_without_a_call(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = stub_service(monkeypatch, turn_actions, "clone_session_workflow")

    result = await runs_tools.clone_workflow(
        run_context(deps), model="pypsa-eur", url="http://repo"
    )

    assert result == {"error": "pass model or url, not both"}
    assert not clone.called


async def test_clone_workflow_neither_set_clones_the_default_workflow(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = stub_service(
        monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned()
    )

    result = await runs_tools.clone_workflow(run_context(deps))

    assert clone.kwargs == {"workflow": None, "ref": None}
    assert result == {
        "status": "cloning",
        "monitor_id": str(MONITOR_ID),
    }


async def test_clone_workflow_visible_without_exec_config(deps: TurnDeps) -> None:
    """clone_workflow only queues an app-owned clone, so it shows without exec."""
    deps.exec = None

    names = await tool_names(deps)

    assert "clone_workflow" in names
    assert names & EXEC_TOOLS == set()
    assert {"list_networks", "save_report"} <= names


async def test_cancel_run_returns_the_body_and_never_halts(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = RUN_ID
    cancel = stub_service(
        monkeypatch,
        turn_actions,
        "cancel_session_run_action",
        returns=AgentRunCancelResponse(
            run_id=uuid.UUID(run_id),
            status="CANCELLED",
            cancelled=True,
            cancelling=False,
        ),
    )

    result = await runs_tools.cancel_run(run_context(deps), run_id)

    assert cancel.args[3] == uuid.UUID(run_id)
    assert result["cancelled"] is True
    assert deps.halt is None
    assert "write_file" in await tool_names(deps)
    assert "cancel_run" in await tool_names(deps)


async def test_cancel_run_refusal_comes_back_as_an_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = RUN_ID
    stub_service(
        monkeypatch,
        turn_actions,
        "cancel_session_run_action",
        raises=ForbiddenError("not yours"),
    )

    result = await runs_tools.cancel_run(run_context(deps), run_id)

    assert result == {"error": "not yours"}
    assert deps.halt is None


async def test_clone_workflow_forwards_an_arbitrary_model_id(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = stub_service(
        monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned()
    )

    await runs_tools.clone_workflow(run_context(deps), model="pypsa-brand-new")

    assert clone.kwargs == {"workflow": "pypsa-brand-new", "ref": None}
