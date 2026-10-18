"""The loop translates a PydanticAI run into the SSE event protocol."""

import json
import logging
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.test import TestModel

from pypsa_app.backend.agent import calls, chart_tools, tools
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.loop import turn_deps
from pypsa_app.backend.agent.tools import agent
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
    RunStatus,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.schemas.charts import (
    ChartDefinition,
    ChartLint,
    ChartRenderResponse,
)
from pypsa_app.backend.schemas.network import NetworkEntry, ProjectNetworkListResponse
from pypsa_app.backend.schemas.project import WorkflowStatusResponse
from pypsa_app.backend.schemas.turn import (
    ArmedMonitor,
    ModelConfig,
    MonitorContext,
    ProjectDirInfo,
    RecordedEntry,
    TextEntry,
)
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.errors import ReportConflictError
from pypsa_app.backend.services.agent.results import (
    AgentBundleSubmitResponse,
    AgentReportResponse,
    AgentReportSaved,
    AgentRunCreatedResponse,
    AgentWorkflowClonedResponse,
)
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.runs.access import RunRequestError
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from runner.percall.executor import ExecResult, LocalExecutor
from runner.percall.models import ExecConfig
from tests.helpers.agent import collect_events, make_turn
from tests.helpers.agent_services import stub_service

FIXTURE_KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


class _RecordingExecutor:
    """Records every run call and returns a canned success result."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def run(
        self,
        argv,
        cwd,
        timeout,  # noqa: ASYNC109 matches the Executor protocol
        output_cap,
        *,
        job="tool",
        stage=None,
        policy=None,
    ):
        self.calls.append(argv)
        return ExecResult(
            stdout="ok", stderr="", exit_code=0, truncated=False, timed_out=False
        )


USER_ID = uuid.UUID("0000beef-0000-0000-0000-000000000000")
PROJECT_ID = uuid.UUID("dead0000-0000-0000-0000-000000000000")
SESSION_ID = uuid.UUID("5e550000-0000-0000-0000-000000000000")
CHAT = {
    "chat": ModelConfig(
        model="claude-sonnet-4-5",
        api_key="k",
        base_url="https://api.anthropic.com/v1/",
    )
}


@pytest.fixture(autouse=True)
def _rows(engine_db) -> None:
    """The user, project and session every request below carries, so a tool's
    service call resolves the turn's access on a real row."""
    engine_db.add(
        User(
            id=USER_ID,
            username="loop-user",
            role=UserRole.MEMBER,
            status=UserStatus.ACTIVE,
        )
    )
    project = Project(id=PROJECT_ID, name="p")
    project.members.append(ProjectMember(user_id=USER_ID, role=ProjectRole.OWNER))
    engine_db.add(project)
    engine_db.add(AgentSession(id=SESSION_ID, user_id=USER_ID, project_id=PROJECT_ID))
    engine_db.commit()


def _request(
    prompt: str = "list my networks",
    history: list | None = None,
    instructions: str | None = None,
    skills: list[str] | None = None,
    monitors: MonitorContext | None = None,
    invoked_skills: list[str] | None = None,
) -> TurnInput:
    return make_turn(
        session_id=SESSION_ID,
        user_id=USER_ID,
        project_id=PROJECT_ID,
        prompt=prompt,
        history=history or [],
        instructions=instructions,
        skills=skills or [],
        invoked_skills=invoked_skills or [],
        monitors=monitors or MonitorContext(),
        roles=CHAT,
    )


def _exec_request(
    project: ProjectDirInfo | None = None, skills: list[str] | None = None
) -> TurnInput:
    return make_turn(
        session_id=SESSION_ID,
        user_id=USER_ID,
        project_id=PROJECT_ID,
        prompt="run the workflow",
        skills=skills or [],
        roles=CHAT,
        exec=ExecConfig(
            python="python3",
            timeout=30,
            output_cap=4096,
            default_repo_url="http://repo",
            dryrun_timeout=300,
            report_run_timeout=600,
        ),
        project=project
        or ProjectDirInfo(
            project_id=str(PROJECT_ID),
            workflow_url="http://repo",
            workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
            stage="pre-bundle",
        ),
    )


def _created(name: str = "config.yaml") -> AgentRunCreatedResponse:
    return AgentRunCreatedResponse(
        run_id=RUN_ID, status="queued", name=name, monitor_id=MONITOR_ID
    )


RUN_ID = uuid.UUID("8a3a2e6e-0000-0000-0000-000000000000")
MONITOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
NETWORKS = ProjectNetworkListResponse(
    data=[
        NetworkEntry(
            path="results/a.record", state="ready", name="scenario-a", origin="upload"
        )
    ]
)


def _stub_networks(monkeypatch: pytest.MonkeyPatch):
    return stub_service(monkeypatch, tools, "list_project_networks", returns=NETWORKS)


async def test_plain_text_turn() -> None:
    with agent.override(
        model=TestModel(call_tools=[], custom_output_text="Hello there")
    ):
        events = await collect_events(_request())
    names = [n for n, _ in events]
    assert names[-1] == "done"
    text_deltas = [d for n, d in events if n == "text-delta"]
    assert len(text_deltas) > 1
    text = "".join(d.get("delta", "") for d in text_deltas)
    assert text == "Hello there"
    assert any(n == "usage" for n, _ in events)


async def test_tool_call_turn_emits_tool_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_networks(monkeypatch)

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="list_networks", json_args="{}")}
        else:
            yield "You have one network."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(_exec_request())

    names = [n for n, _ in events]
    assert "tool-call" in names
    assert "tool-result" in names
    tool_call = next(d for n, d in events if n == "tool-call")
    assert tool_call["name"] == "list_networks"


async def test_tool_calling_turn_emits_one_history_event_with_call_and_return(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="list_networks", json_args="{}")}
        else:
            yield "You have one network."

    _stub_networks(monkeypatch)

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(_exec_request())

    history_events = [d for n, d in events if n == "history"]
    assert len(history_events) == 1
    messages = history_events[0]["messages"]
    part_kinds = {
        part["part_kind"] for message in messages for part in message["parts"]
    }
    assert "tool-call" in part_kinds
    assert "tool-return" in part_kinds
    # Emitted right before usage, per the wire contract.
    names = [n for n, _ in events]
    assert names.index("history") == names.index("usage") - 1


async def test_replaying_recorded_history_hands_tool_return_to_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second turn replaying a RecordedEntry must see the prior tool call/return."""

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="list_networks", json_args="{}")}
        else:
            yield "You have one network."

    _stub_networks(monkeypatch)

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        first_events = await collect_events(_exec_request())

    recorded_messages = next(d for n, d in first_events if n == "history")["messages"]

    received: list[list] = []

    async def stream_model_2(messages, info: AgentInfo):
        received.append(list(messages))
        yield "Understood."

    request = _request(
        prompt="anything else?",
        history=[RecordedEntry(messages=recorded_messages)],
    )
    with agent.override(model=FunctionModel(stream_function=stream_model_2)):
        await collect_events(request)

    assert received, "the second turn never reached the model"
    seen_parts = [part.part_kind for m in received[0] for part in m.parts]
    assert "tool-call" in seen_parts
    assert "tool-return" in seen_parts


async def test_text_entry_history_becomes_user_and_assistant_messages() -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = _request(
        prompt="and then?",
        history=[
            TextEntry(role="user", content="earlier question"),
            TextEntry(role="assistant", content="earlier answer"),
        ],
    )
    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(request)

    assert received
    seen = received[0]
    # Two history messages plus the new prompt request.
    assert len(seen) == 3
    assert seen[0].parts[0].content == "earlier question"
    assert seen[1].parts[0].content == "earlier answer"
    assert seen[2].parts[0].content == "and then?"


async def test_invalid_recorded_history_yields_error_and_single_done() -> None:
    request = _request(history=[RecordedEntry(messages=[{"not": "a valid message"}])])

    events = await collect_events(request)

    names = [n for n, _ in events]
    assert names.count("done") == 1
    assert "error" in names
    assert names[-1] == "done"


async def test_session_instructions_reach_the_model_request() -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = _request(instructions="Answer in French.")
    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(request)

    assert received
    assert "Answer in French." in received[0][-1].instructions


async def test_missing_session_instructions_do_not_break_the_request() -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_request())

    assert received
    assert received[0][-1].instructions is not None


async def test_retrieval_discipline_reaches_the_model_request() -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_request())

    assert received
    assert "Retrieval discipline" in received[0][-1].instructions


async def test_root_instructions_reach_every_request() -> None:
    """The root prose and the skill catalog are always on."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_request())
        await collect_events(_exec_request())

    assert len(received) == 2
    for messages in received:
        assert "PyPSA study consultant" in messages[-1].instructions
        assert "Skills you load yourself with `load_skill`" in messages[-1].instructions
        assert "- study:" in messages[-1].instructions


async def test_first_request_orders_system_opening_body_then_catalog() -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_request())

    instructions = received[0][-1].instructions
    assert instructions is not None
    body = TREE.default.body.strip()
    assert body
    opening = instructions.index(TREE.system.strip().splitlines()[0])
    body_idx = instructions.index(body)
    catalog_idx = instructions.index(TREE.render("skill-catalog"))
    assert opening < body_idx < catalog_idx


async def test_primary_body_names_only_registered_tools() -> None:
    infos: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_request())

    mentioned = set(re.findall(r"`([a-z][a-z0-9_]*)`", TREE.default.body))
    assert "load_skill" in mentioned
    registered = {t.name for t in infos[0].function_tools}
    named = mentioned - {skill.name for skill in TREE.skills}
    assert named <= registered, named - registered


async def test_study_instructions_reach_the_model_request_when_study_skill_loaded() -> (
    None
):
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_exec_request(skills=["study"]))

    assert received
    instructions = received[0][-1].instructions
    assert "check_artifacts" in instructions
    assert "submit_bundle" in instructions


async def test_study_instructions_absent_in_light_mode() -> None:
    """The study body stays off without the skill, even with a project."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_exec_request())

    assert received
    instructions = received[0][-1].instructions
    assert "check_artifacts" not in instructions
    assert "submit_bundle" not in instructions


async def test_unknown_skill_is_dropped_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A stale skill name runs as if the request had no skills."""
    received: list[list] = []
    infos: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        infos.append(info)
        yield "ok"

    with (
        caplog.at_level(logging.WARNING, logger="pypsa_app.backend.agent.loop"),
        agent.override(model=FunctionModel(stream_function=stream_model)),
    ):
        events = await collect_events(_request(skills=["gone"]))

    assert "submit_bundle" not in received[0][-1].instructions
    assert "submit_bundle" not in {t.name for t in infos[0].function_tools}
    assert events[-1] == ("done", {})
    record = next(r for r in caplog.records if r.levelno == logging.WARNING)
    assert record.session_id == str(SESSION_ID)
    assert record.skill == "gone"


async def test_loop_drops_an_invoked_skill_the_tree_does_not_carry() -> None:
    request = _request(skills=["study", "gone"], invoked_skills=["study", "gone"])
    deps = turn_deps(request, executor=LocalExecutor(), registry=BackendRegistry())
    assert deps.skills == {"study"}
    assert deps.invoked_skills == frozenset({"study"})


STUDY_TOOLS = {"write_artifact", "submit_bundle", "check_artifacts"}


def _tool_names(info: AgentInfo) -> set[str]:
    return {t.name for t in info.function_tools}


async def test_load_skill_widens_the_next_request_in_the_same_run() -> None:
    infos: list[AgentInfo] = []
    instructions: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        instructions.append(messages[-1].instructions or "")
        if len(messages) == 1:
            args = json.dumps({"skill": "study"})
            yield {0: DeltaToolCall(name="load_skill", json_args=args)}
        else:
            yield "Loaded."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_exec_request())

    assert len(infos) == 2
    assert "load_skill" in _tool_names(infos[0])
    assert not STUDY_TOOLS & _tool_names(infos[0])
    assert STUDY_TOOLS <= _tool_names(infos[1])
    body = TREE.skill("study").body.strip()
    assert body not in instructions[0]
    assert body in instructions[1]
    line = f"- study: {TREE.skill('study').description}"
    assert line in instructions[0]
    assert line in instructions[1]


async def test_request_skills_offer_study_tools_without_a_load_call() -> None:
    infos: list[AgentInfo] = []
    instructions: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        instructions.append(messages[-1].instructions or "")
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_exec_request(skills=["study"]))

    assert STUDY_TOOLS <= _tool_names(infos[0])
    assert TREE.skill("study").body.strip() in instructions[0]


async def test_load_skill_unknown_name_retries_and_keeps_tools() -> None:
    infos: list[AgentInfo] = []
    retries: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="load_skill", json_args='{"skill": "nope"}')}
        else:
            retries.append(str(messages[-1].parts[0].content))
            yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_exec_request())

    assert "No skill named 'nope'. Known skills: study." in retries[0]
    assert not STUDY_TOOLS & _tool_names(infos[1])
    assert "load_skill" in _tool_names(infos[1])


async def test_load_skill_twice_is_a_noop() -> None:
    results: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        if len(messages) < 4:
            yield {0: DeltaToolCall(name="load_skill", json_args='{"skill": "study"}')}
        else:
            results.append(str(messages[-1].parts[0].content))
            yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_exec_request())

    assert "'already': True" in results[0]


async def test_halt_strips_the_load_tool_too(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_service(monkeypatch, turn_actions, "start_session_run", returns=_created("c"))
    infos: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_exec_request())

    assert "load_skill" in _tool_names(infos[0])
    assert infos[1].function_tools == []


async def test_clone_workflow_does_not_halt_the_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A clone in flight leaves tools on and tells the model nothing to end on."""
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        returns=AgentWorkflowClonedResponse(task_id="t1", monitor_id=MONITOR_ID),
    )
    infos: list[AgentInfo] = []
    instructions: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        instructions.append(messages[-1].instructions or "")
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="clone_workflow", json_args="{}")}
        else:
            yield "Cloning."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_exec_request())

    assert len(infos) == 2
    assert len(infos[1].function_tools) > 0
    assert "end your reply" not in instructions[1]
    assert "Tools are off" not in instructions[1]


async def test_monitor_instructions_reach_the_model_request() -> None:
    """The armed list and the settled notes both land in the model's
    instructions, in the wording `monitor_instructions` renders."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = _request(
        monitors=MonitorContext(
            armed=[
                ArmedMonitor(
                    id="mon-1",
                    kind="run",
                    subject_id="run-1",
                    name="a.yaml",
                    started_at="2026-01-01T00:00:00",
                    deadline=None,
                ),
                ArmedMonitor(
                    id="mon-2",
                    kind="task",
                    subject_id="task-1",
                    name="workflow clone",
                    started_at="2026-01-01T00:05:00",
                    deadline="2026-01-01T00:35:00",
                ),
            ],
            notes=["Monitor mon-3 on run b.yaml (run-2) cleared: CANCELLED."],
        )
    )
    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(request)

    assert received
    instructions = received[0][-1].instructions
    assert (
        "Armed monitors, already waking this session, never re-arm one "
        "(a listed live run allows one `get_run_status` read per turn):"
    ) in instructions
    # A monitor's own kind renders, not a word hardcoded regardless of it, so
    # a task monitor is never read as a run.
    assert "run a.yaml, id run-1, monitor mon-1" in instructions
    assert "armed 2026-01-01T00:00:00, deadline none" in instructions
    assert "task workflow clone, id task-1, monitor mon-2" in instructions
    assert "armed 2026-01-01T00:05:00, deadline 2026-01-01T00:35:00" in instructions
    assert "Since your last turn:" in instructions
    assert "Monitor mon-3 on run b.yaml (run-2) cleared: CANCELLED." in instructions


async def test_monitor_instructions_empty_without_a_context() -> None:
    """No `monitors` block on the request renders no monitor instructions."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_request())

    assert received
    instructions = received[0][-1].instructions
    assert "Armed monitors" not in instructions
    assert "Since your last turn" not in instructions


async def test_usage_carries_cache_token_counts() -> None:
    with agent.override(
        model=TestModel(call_tools=[], custom_output_text="Hello there")
    ):
        events = await collect_events(_request())

    usage = next(d for n, d in events if n == "usage")
    assert usage["cache_read_tokens"] == 0
    assert usage["cache_write_tokens"] == 0


RID = uuid.UUID("8a3a2e6e-0000-0000-0000-000000000000")


async def _report_turn(calls: list[tuple[str, dict]]) -> list:
    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {
                i: DeltaToolCall(name=n, json_args=json.dumps(a))
                for i, (n, a) in enumerate(calls)
            }
        else:
            yield "Done."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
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
    events = await _report_turn([("save_report", {"markdown": "## A\nx"})])
    refs = [d for n, d in events if n == "report-ref"]
    assert len(refs) == 1
    assert refs[0]["report_id"] == str(RID)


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
        [("edit_report", {"old_string": "", "new_string": "y"})]
    )
    refs = [d for n, d in events if n == "report-ref"]
    assert len(refs) == 1
    assert refs[0]["report_id"] == str(RID)
    assert refs[0]["name"] == "Findings"


async def test_edit_report_422_emits_no_report_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "edit_report_action",
        raises=DomainError("Snippet not found.", status_code=422),
    )
    events = await _report_turn(
        [("edit_report", {"old_string": "q", "new_string": "y"})]
    )
    assert not [d for n, d in events if n == "report-ref"]
    result = next(d for n, d in events if n == "tool-result")
    assert "not found" in result["summary"]


async def test_save_report_409_surfaces_current_and_emits_no_report_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "save_report_action",
        raises=ReportConflictError(
            {
                "report_id": str(RID),
                "name": "R",
                "markdown": "server copy",
                "updated_at": "2024-01-01T00:00:00",
            }
        ),
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"markdown": "mine", "updated_at": "2023-12-31T00:00:00"})
            yield {0: DeltaToolCall(name="save_report", json_args=args)}
        else:
            yield "Saved."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(_request())

    assert not [d for n, d in events if n == "report-ref"]
    result = next(d for n, d in events if n == "tool-result")
    assert "current" in result["summary"]
    assert "server copy" in result["summary"]


async def test_snakemake_execute_emits_no_run_created(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(
        monkeypatch, turn_actions, "start_session_run", returns=_created("run-x")
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml", "execute": True})
            yield {0: DeltaToolCall(name="snakemake", json_args=args)}
        else:
            yield "Dispatched."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(_exec_request())

    names = [n for n, _ in events]
    assert "tool-result" in names
    assert "run-created" not in names


async def test_run_config_emits_no_run_created(monkeypatch: pytest.MonkeyPatch) -> None:
    route = stub_service(
        monkeypatch, turn_actions, "start_session_run", returns=_created()
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(_exec_request())

    assert route.called
    assert route.kwargs == {
        "configfile": "config.yaml",
        "targets": None,
        "snakemake_args": None,
        "pull": None,
        "backend": None,
    }
    names = [n for n, _ in events]
    assert "run-created" not in names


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

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_exec_request())

    assert route.kwargs["backend"] == "zecm"


async def test_snakemake_execute_posts_the_named_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    route = stub_service(
        monkeypatch, turn_actions, "start_session_run", returns=_created()
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps(
                {"configfile": "config.yaml", "execute": True, "backend": "zecm"}
            )
            yield {0: DeltaToolCall(name="snakemake", json_args=args)}
        else:
            yield "Dispatched."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_exec_request())

    assert route.kwargs["backend"] == "zecm"


async def test_run_config_backend_refusal_is_an_error_result_without_a_halt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    detail = "You don't have access to the requested backend"
    stub_service(
        monkeypatch,
        turn_actions,
        "start_session_run",
        raises=RunRequestError(403, detail),
    )
    tools_on_retry: list[list[str]] = []

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml", "backend": "nope"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            tools_on_retry.append([t.name for t in info.function_tools])
            yield "That backend is not available."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(_exec_request())

    result = next(d for n, d in events if n == "tool-result")
    assert detail in result["summary"]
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
        roles=CHAT,
        project=project,
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(request)

    result = next(d for n, d in events if n == "tool-result")
    assert str(RUN_ID) in result["summary"]


async def test_run_config_unknown_configfile_surfaces_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "start_session_run",
        raises=DomainError(
            "workflow has no config/does-not-exist.yaml", status_code=404
        ),
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config/does-not-exist.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "That config does not exist."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(_exec_request())

    names = [n for n, _ in events]
    assert "run-created" not in names
    result = next(d for n, d in events if n == "tool-result")
    assert "does-not-exist" in result["summary"]


async def test_submit_bundle_emits_no_run_created(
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
            model="pypsa-eur",
            configfile=".pypsa-app/sessions/s1/runs/1/config.yaml",
            targets=["results/networks/base_s.nc"],
            manifest_path=".pypsa-app/sessions/s1/runs/1/manifest.json",
            monitor_id=MONITOR_ID,
        ),
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="submit_bundle", json_args="{}")}
        else:
            yield "Bundle dispatched."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(_exec_request(skills=["study"]))

    result = next(d for n, d in events if n == "tool-result")
    assert str(RUN_ID) in result["summary"]
    names = [n for n, _ in events]
    assert "run-created" not in names


async def test_snakemake_dry_run_emits_no_run_created(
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
            args = json.dumps({"configfile": "config.yaml", "execute": False})
            yield {0: DeltaToolCall(name="snakemake", json_args=args)}
        else:
            yield "Dry run done."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(_exec_request(project))

    names = [n for n, _ in events]
    assert "tool-result" in names
    assert "run-created" not in names


async def test_turn_events_uses_the_injected_executor(tmp_path: Path) -> None:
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

    with agent.override(model=FunctionModel(stream_function=stream_model)):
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
    directive = '::chart{source="statistics" networks=\'["n1"]\'}'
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
        chart_tools,
        "render_chart_response",
        returns=ChartRenderResponse.model_construct(
            definition=ChartDefinition(**definition),
            spec=None,
            networks=[],
            directive=directive,
            title="Capacity mix",
            lint=lint,
        ),
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"source": "statistics", "networks": ["n1"]})
            yield {0: DeltaToolCall(name="create_chart", json_args=args)}
        else:
            yield "Here is the chart."

    request = make_turn(
        session_id=SESSION_ID,
        user_id=USER_ID,
        project_id=PROJECT_ID,
        prompt="chart the capacity mix",
        roles=CHAT,
        project=ProjectDirInfo(
            project_id=str(PROJECT_ID),
            workflow_url="http://repo",
            workdir=str(project_dir),
        ),
    )

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(request)

    created = next(d for n, d in events if n == "chart")
    assert route.called
    assert created["definition"] == definition
    assert "spec" not in created
    assert created["project_id"] == str(PROJECT_ID)
    assert created["title"] == "Capacity mix"
    assert created["directive"] == directive


async def test_provider_error_becomes_error_event() -> None:
    async def stream_boom(messages, info: AgentInfo):
        msg = "rate limited"
        raise RuntimeError(msg)
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    with agent.override(model=FunctionModel(stream_function=stream_boom)):
        events = await collect_events(_request())
    assert events[-1][0] == "done"
    assert any(n == "error" for n, _ in events)


async def test_provider_http_error_event_carries_its_status() -> None:
    async def stream_refused(messages, info: AgentInfo):
        raise ModelHTTPError(
            status_code=401, model_name="llama3", body={"error": "bad key"}
        )
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    with agent.override(model=FunctionModel(stream_function=stream_refused)):
        events = await collect_events(_request())

    error = next(d for n, d in events if n == "error")
    assert error["kind"] == "provider"
    assert error["status"] == 401


@pytest.mark.parametrize(
    "body",
    [{"message": "model not allowed"}, {"error": {"message": "model not allowed"}}],
)
async def test_provider_http_error_event_carries_the_providers_message(
    body: dict,
) -> None:
    async def stream_refused(messages, info: AgentInfo):
        raise ModelHTTPError(status_code=400, model_name="llama3", body=body)
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    with agent.override(model=FunctionModel(stream_function=stream_refused)):
        events = await collect_events(_request())

    error = next(d for n, d in events if n == "error")
    assert error["message"] == "model not allowed"


async def test_non_http_provider_failure_event_has_null_status() -> None:
    async def stream_boom(messages, info: AgentInfo):
        msg = "connection reset"
        raise RuntimeError(msg)
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    with agent.override(model=FunctionModel(stream_function=stream_boom)):
        events = await collect_events(_request())

    error = next(d for n, d in events if n == "error")
    assert error["kind"] == "provider"
    assert error["status"] is None


async def test_unreachable_endpoint_becomes_error_event() -> None:
    request = make_turn(
        # Port 9 is unassigned locally, so the connection fails fast.
        roles={"chat": ModelConfig(model="llama3", base_url="http://127.0.0.1:9/v1")},
    )
    events = await collect_events(request)
    assert events[-1][0] == "done"
    assert any(n == "error" for n, _ in events)


async def test_run_config_monitor_halts_and_hides_every_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run_config dispatch that comes back with a monitor_id halts, the
    model's next request carries no tools at all and the halt notice, so it
    gets exactly one more request to report and end the turn."""
    stub_service(monkeypatch, turn_actions, "start_session_run", returns=_created())
    received_messages: list[list] = []
    received_info: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        received_messages.append(list(messages))
        received_info.append(info)
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched, I'll let you know."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(_exec_request())

    assert len(received_info) == 2
    assert len(received_info[0].function_tools) > 0
    assert received_info[1].function_tools == []
    instructions = received_messages[1][-1].instructions or ""
    assert (
        f"Tools are off for the rest of this turn: monitor {MONITOR_ID} armed on run "
        "config.yaml. Tell the user what is running and end your reply."
    ) in instructions
    names = [n for n, _ in events]
    assert names.count("tool-call") == 1
    assert "done" in names


async def test_tool_call_budget_exhausted_yields_budget_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model that keeps calling a tool forever hits the per-turn budget
    instead of looping past it, and the stream reports why."""
    _stub_networks(monkeypatch)

    async def stream_model(messages, info: AgentInfo):
        yield {0: DeltaToolCall(name="list_networks", json_args="{}")}

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(_exec_request())

    names = [n for n, _ in events]
    assert names.count("tool-call") == 25
    error = next(d for n, d in events if n == "error")
    assert error == {
        "kind": "budget",
        "message": "Tool-call budget of 25 exhausted for this turn",
    }
    assert names[-1] == "done"
    # The 25 tool calls the model made before hitting the budget must still
    # land in history and usage, not vanish with the exhausted run.
    assert "history" in names
    assert "usage" in names
    history = next(d for n, d in events if n == "history")
    assert history["messages"]
    assert names.index("history") < names.index("error")
    assert names.index("usage") < names.index("error")


async def test_tree_request_budget_exhausted_yields_budget_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model that keeps requesting past the tree budget ends the turn with a
    `budget` error naming the request budget, after usage."""
    monkeypatch.setattr("pypsa_app.backend.agent.deps.TREE_REQUEST_BUDGET", 3)
    _stub_networks(monkeypatch)

    async def stream_model(messages, info: AgentInfo):
        yield {0: DeltaToolCall(name="list_networks", json_args="{}")}

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(_exec_request())

    names = [n for n, _ in events]
    assert names.index("usage") < names.index("error")
    error = next(d for n, d in events if n == "error")
    assert error["kind"] == "budget"
    assert "Request budget of 3" in error["message"]
    assert names.count("done") == 1
    assert names[-1] == "done"


def test_to_history_maps_a_summary_to_one_user_request() -> None:
    from pydantic_ai.messages import ModelRequest

    from pypsa_app.backend.agent.loop import to_history
    from pypsa_app.backend.schemas.turn import SummaryEntry

    [message] = to_history([SummaryEntry(content="we chose the 2030 case")])

    assert isinstance(message, ModelRequest)
    [part] = message.parts
    assert part.content == TREE.render(
        "compacted-history", summary="we chose the 2030 case"
    )  # type: ignore[union-attr]
    assert "we chose the 2030 case" in part.content  # type: ignore[union-attr]
