"""The loop's SSE events: the tool results and events."""

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.test import TestModel

from pypsa_app.backend.agent import calls, charts_tools
from pypsa_app.backend.errors import (
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    ProjectRole,
    RunStatus,
)
from pypsa_app.backend.schemas.agent import ChartPart, ReportRefPart
from pypsa_app.backend.schemas.charts import (
    ChartLint,
    ChartRenderResponse,
    StatisticsChart,
)
from pypsa_app.backend.schemas.project import WorkflowStatusResponse
from pypsa_app.backend.schemas.report import ReportResponse
from pypsa_app.backend.schemas.turn import (
    ProjectDirInfo,
)
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.results import (
    AgentBundleSubmitResponse,
    AgentReportResponse,
    AgentReportSaved,
    AgentRunCancelResponse,
)
from pypsa_app.backend.services.agent.turn_sink import (
    MonitorsChanged,
    NewPart,
    ToolResult,
    Usage,
)
from pypsa_app.backend.services.reports.document import ReportConflictError
from runner.calls.call import Call, ExecResult
from tests.backend.agent.loop.helpers import (
    CHAT,
    MONITOR_ID,
    PROJECT_ID,
    RUN_ID,
    SESSION_ID,
    USER_ID,
    _created,
    _exec_request,
    _request,
)
from tests.helpers.agent import collect_events, make_turn, of
from tests.helpers.agent_llm import patch_build_model
from tests.helpers.agent_services import stub_service


class _RecordingExecutor:
    """Records every run call and returns a canned success result."""

    pixi = "pixi"

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def stream(self, call: Call):
        self.calls.append(call.argv)
        yield ExecResult(
            stdout="", stderr="", exit_code=0, truncated=False, timed_out=False
        )


async def test_usage_carries_cache_token_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_build_model(
        monkeypatch, TestModel(call_tools=[], custom_output_text="Hello there")
    )
    events = await collect_events(_request())

    usage = of(events, Usage)[0]
    assert usage.cache_read_tokens == 0
    assert usage.cache_write_tokens == 0


RID = uuid.UUID("8a3a2e6e-0000-0000-0000-000000000000")


def _ref_parts(events: list) -> list[ReportRefPart]:
    """The report-ref parts the events add."""
    return [e.part for e in of(events, NewPart) if isinstance(e.part, ReportRefPart)]


def _touched(events: list) -> list:
    return of(events, ToolResult)[0].touched


async def _report_turn(
    monkeypatch: pytest.MonkeyPatch, calls: list[tuple[str, dict]]
) -> list:
    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {
                i: DeltaToolCall(name=n, json_args=json.dumps(a))
                for i, (n, a) in enumerate(calls)
            }
        else:
            yield "Done."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    return await collect_events(_request())


async def test_save_report_emits_report_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "save_report_action",
        returns=AgentReportSaved(
            report_id=RID, name="Findings", updated_at=datetime(2024, 1, 1, tzinfo=UTC)
        ),
    )
    events = await _report_turn(monkeypatch, [("save_report", {"markdown": "## A\nx"})])
    refs = _ref_parts(events)
    assert len(refs) == 1
    assert refs[0].report_id == RID
    assert refs[0].name == "Findings"
    assert _touched(events) == ["project-contents", "reports"]


async def test_edit_report_emits_report_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "edit_report_action",
        returns=AgentReportResponse(
            report_id=RID,
            name="Findings",
            markdown="y",
            updated_at=datetime(2024, 1, 1, tzinfo=UTC),
        ),
    )
    events = await _report_turn(
        monkeypatch, [("edit_report", {"old_string": "", "new_string": "y"})]
    )
    refs = _ref_parts(events)
    assert len(refs) == 1
    assert refs[0].report_id == RID
    assert refs[0].name == "Findings"


async def test_edit_report_422_emits_no_report_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "edit_report_action",
        raises=UnprocessableError("Snippet not found."),
    )
    events = await _report_turn(
        monkeypatch, [("edit_report", {"old_string": "q", "new_string": "y"})]
    )
    assert not _ref_parts(events)
    assert "not found" in of(events, ToolResult)[0].summary


async def test_save_report_409_surfaces_current_and_emits_no_report_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "save_report_action",
        raises=ReportConflictError(
            ReportResponse(
                id=RID,
                name="R",
                project_id=RID,
                markdown="server copy",
                effective_role=ProjectRole.EDITOR,
                created_at=datetime(2024, 1, 1, tzinfo=UTC),
                updated_at=datetime(2024, 1, 1, tzinfo=UTC),
            )
        ),
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"markdown": "mine", "updated_at": "2023-12-31T00:00:00"})
            yield {0: DeltaToolCall(name="save_report", json_args=args)}
        else:
            yield "Saved."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_request())

    assert not _ref_parts(events)
    summary = of(events, ToolResult)[0].summary
    assert "current" in summary
    assert "The report changed since you opened it." in summary


async def test_run_config_yields_a_tool_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(
        monkeypatch, turn_actions, "start_session_run", returns=_created("run-x")
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    assert of(events, ToolResult)
    assert len(of(events, MonitorsChanged)) == 1


async def test_cancel_run_result_carries_the_runs_resource(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "cancel_session_run_action",
        returns=AgentRunCancelResponse(
            run_id=uuid.uuid4(), status="CANCELLED", cancelled=True, cancelling=False
        ),
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"run_id": str(uuid.uuid4())})
            yield {0: DeltaToolCall(name="cancel_run", json_args=args)}
        else:
            yield "Cancelled."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    assert of(events, ToolResult)[0].touched == ["runs"]


async def test_run_config_passes_the_route_kwargs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    route = stub_service(
        monkeypatch, turn_actions, "start_session_run", returns=_created()
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request())

    assert route.called
    assert route.kwargs == {
        "configfile": "config.yaml",
        "targets": None,
        "snakemake_args": None,
        "pull": None,
        "backend": None,
    }


async def test_run_config_posts_the_named_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    route = stub_service(
        monkeypatch, turn_actions, "start_session_run", returns=_created()
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml", "backend": "zecm"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request())

    assert route.kwargs["backend"] == "zecm"


async def test_run_config_posts_the_named_backend_with_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    route = stub_service(
        monkeypatch, turn_actions, "start_session_run", returns=_created()
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps(
                {"configfile": "config.yaml", "backend": "zecm", "targets": ["all"]}
            )
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request())

    assert route.kwargs["backend"] == "zecm"
    assert route.kwargs["targets"] == ["all"]


async def test_run_config_backend_refusal_is_an_error_result_without_a_halt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    detail = "You don't have access to the requested backend"
    stub_service(
        monkeypatch,
        turn_actions,
        "start_session_run",
        raises=ForbiddenError(detail),
    )
    tools_on_retry: list[list[str]] = []

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml", "backend": "nope"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            tools_on_retry.append([t.name for t in info.function_tools])
            yield "That backend is not available."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    result = of(events, ToolResult)[0]
    assert detail in result.summary
    assert not of(events, MonitorsChanged)
    # A halted turn strips every tool from the model's next request.
    assert "run_config" in tools_on_retry[0]


async def test_run_config_available_without_exec_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run_config is gated on project presence only, so it works in light mode
    (no exec config) as well as study."""
    stub_service(monkeypatch, turn_actions, "start_session_run", returns=_created())
    project = ProjectDirInfo(
        project_id=str(PROJECT_ID),
        workflow_url="http://repo",
        workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
    )
    request = make_turn(
        session_id=SESSION_ID,
        user_id=USER_ID,
        project_id=PROJECT_ID,
        prompt="run the workflow",
        model=CHAT,
        project=project,
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(request)

    result = of(events, ToolResult)[0]
    assert str(RUN_ID) in result.summary


async def test_run_config_unknown_configfile_surfaces_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "start_session_run",
        raises=NotFoundError("workflow has no config/does-not-exist.yaml"),
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config/does-not-exist.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "That config does not exist."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    result = of(events, ToolResult)[0]
    assert "does-not-exist" in result.summary


async def test_submit_bundle_summary_names_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "submit_session_bundle",
        returns=AgentBundleSubmitResponse(
            run_id=RUN_ID,
            name="bundle-run-1",
            status=RunStatus.QUEUED,
            configfile=".pypsa-app/sessions/s1/runs/1/config.yaml",
            targets=["results/networks/base_s.nc"],
            monitor_id=MONITOR_ID,
        ),
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="submit_bundle", json_args="{}")}
        else:
            yield "Bundle dispatched."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request(skills=["study"]))

    result = of(events, ToolResult)[0]
    assert str(RUN_ID) in result.summary
    assert len(of(events, MonitorsChanged)) == 1


async def test_dry_run_yields_a_tool_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = ProjectDirInfo(
        project_id=str(PROJECT_ID),
        workflow_url="http://repo",
        workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
    )
    stub_service(
        monkeypatch,
        calls,
        "workflow_status",
        returns=WorkflowStatusResponse(status="absent"),
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="dry_run", json_args=args)}
        else:
            yield "Dry run done."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request(project))

    assert of(events, ToolResult)


async def test_turn_events_uses_the_injected_executor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`executor=` overrides TurnDeps' default LocalExecutor for the whole turn."""
    project = ProjectDirInfo(
        project_id=str(PROJECT_ID), workflow_url="http://repo", workdir=str(tmp_path)
    )
    executor = _RecordingExecutor()

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"command": "echo hi"})
            yield {0: DeltaToolCall(name="run_shell", json_args=args)}
        else:
            yield "done"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request(project), executor=executor)

    assert executor.calls == [["/bin/sh", "-c", "echo hi"]]


async def test_create_chart_emits_chart_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_dir = tmp_path / "projects" / str(PROJECT_ID)
    project_dir.mkdir(parents=True)
    definition = {
        "source": "statistics",
        "form": "bar",
        "query": {"metric": "optimal_capacity"},
        "networks": ["n1"],
        "facet": None,
    }
    directive = '::chart{source="statistics" form="bar" networks=\'["n1"]\'}'
    lint = ChartLint(
        x="carrier",
        series=None,
        series_count=0,
        points=3,
        unit="GW",
        notes=[],
        facet=None,
        panels=1,
    )
    route = stub_service(
        monkeypatch,
        charts_tools,
        "render_chart_response",
        returns=ChartRenderResponse.model_construct(
            definition=StatisticsChart.model_validate(definition),
            spec=None,
            networks=[],
            directive=directive,
            title="Capacity mix",
            lint=lint,
        ),
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"definition": definition})
            yield {0: DeltaToolCall(name="create_chart", json_args=args)}
        else:
            yield "Here is the chart."

    request = make_turn(
        session_id=SESSION_ID,
        user_id=USER_ID,
        project_id=PROJECT_ID,
        prompt="chart the capacity mix",
        model=CHAT,
        project=ProjectDirInfo(
            project_id=str(PROJECT_ID),
            workflow_url="http://repo",
            workdir=str(project_dir),
        ),
    )

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(request)

    charts = [e.part for e in of(events, NewPart) if isinstance(e.part, ChartPart)]
    assert route.called
    assert len(charts) == 1
    created = charts[0]
    assert created.definition == StatisticsChart.model_validate(definition)
    assert created.project_id == PROJECT_ID
    assert created.title == "Capacity mix"
    assert created.directive == directive
    assert "lint" not in created.model_dump()
