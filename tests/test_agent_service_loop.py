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

from pypsa_app.backend.agent import calls, charts_tools, networks_tools
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.loop import GENERIC_FAILURE, RATE_LIMITED, turn_deps
from pypsa_app.backend.errors import (
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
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
from pypsa_app.backend.schemas.agent import ChartPart, ReportRefPart
from pypsa_app.backend.schemas.charts import (
    ChartDefinition,
    ChartLint,
    ChartRenderResponse,
)
from pypsa_app.backend.schemas.exec import ExecConfig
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
from pypsa_app.backend.schemas.turn_events import (
    DoneEvent,
    FailureEvent,
    TextDeltaEvent,
    ToolResultEvent,
    UsageEvent,
)
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.results import (
    AgentBundleSubmitResponse,
    AgentReportResponse,
    AgentReportSaved,
    AgentRunCancelResponse,
    AgentRunCreatedResponse,
    AgentWorkflowClonedResponse,
)
from pypsa_app.backend.services.agent.session_report import ReportConflictError
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.agent.turn_sink import History, NewPart
from runner.calls.call import Call, ExecResult
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.calls.runtime import CallSurface
from runner.envstore import DisabledEnvs
from tests.helpers.agent import EXEC_CONFIG, collect_events, make_turn, of, tool_calls
from tests.helpers.agent_llm import patch_build_model
from tests.helpers.agent_services import stub_service

FIXTURE_KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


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
    return stub_service(
        monkeypatch, networks_tools, "list_project_networks", returns=NETWORKS
    )


async def test_plain_text_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_build_model(
        monkeypatch, TestModel(call_tools=[], custom_output_text="Hello there")
    )
    events = await collect_events(_request())
    text_deltas = of(events, TextDeltaEvent)
    assert len(text_deltas) > 1
    assert "".join(d.delta for d in text_deltas) == "Hello there"
    assert isinstance(events[-1], UsageEvent)
    assert isinstance(events[-2], History)
    assert not of(events, DoneEvent)


async def test_tool_call_turn_emits_tool_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_networks(monkeypatch)

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="list_networks", json_args="{}")}
        else:
            yield "You have one network."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    calls = tool_calls(events)
    assert [c.name for c in calls] == ["list_networks"]
    results = of(events, ToolResultEvent)
    assert [r.id for r in results] == [calls[0].id]
    assert results[0].touched == []
    assert events.index(NewPart(calls[0])) < events.index(results[0])


async def test_tool_calling_turn_emits_one_history_event_with_call_and_return(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="list_networks", json_args="{}")}
        else:
            yield "You have one network."

    _stub_networks(monkeypatch)

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    history_events = of(events, History)
    assert len(history_events) == 1
    messages = history_events[0].messages
    part_kinds = {
        part["part_kind"] for message in messages for part in message["parts"]
    }
    assert "tool-call" in part_kinds
    assert "tool-return" in part_kinds
    # Emitted right before usage, per the wire contract.
    assert (
        events.index(history_events[0]) == events.index(of(events, UsageEvent)[0]) - 1
    )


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

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    first_events = await collect_events(_exec_request())

    recorded_messages = of(first_events, History)[0].messages

    received: list[list] = []

    async def stream_model_2(messages, info: AgentInfo):
        received.append(list(messages))
        yield "Understood."

    request = _request(
        prompt="anything else?",
        history=[RecordedEntry(messages=recorded_messages)],
    )
    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model_2))
    await collect_events(request)

    assert received, "the second turn never reached the model"
    seen_parts = [part.part_kind for m in received[0] for part in m.parts]
    assert "tool-call" in seen_parts
    assert "tool-return" in seen_parts


async def test_text_entry_history_becomes_user_and_assistant_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(request)

    assert received
    seen = received[0]
    # Two history messages plus the new prompt request.
    assert len(seen) == 3
    assert seen[0].parts[0].content == "earlier question"
    assert seen[1].parts[0].content == "earlier answer"
    assert seen[2].parts[0].content == "and then?"


async def test_invalid_recorded_history_yields_a_failure_and_no_done() -> None:
    request = _request(history=[RecordedEntry(messages=[{"not": "a valid message"}])])

    events = await collect_events(request)

    assert [f.kind for f in of(events, FailureEvent)] == ["provider"]
    assert isinstance(events[-1], FailureEvent)
    assert not of(events, DoneEvent)


async def test_session_instructions_reach_the_model_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = _request(instructions="Answer in French.")
    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(request)

    assert received
    assert "Answer in French." in received[0][-1].instructions


async def test_missing_session_instructions_do_not_break_the_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_request())

    assert received
    assert received[0][-1].instructions is not None


async def test_retrieval_discipline_reaches_the_model_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_request())

    assert received
    assert "Retrieval discipline" in received[0][-1].instructions


async def test_root_instructions_reach_every_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The root prose and the skill catalog are always on."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_request())
    await collect_events(_exec_request())

    assert len(received) == 2
    for messages in received:
        assert "PyPSA study consultant" in messages[-1].instructions
        assert "Skills you load yourself with `load_skill`" in messages[-1].instructions
        assert "- study:" in messages[-1].instructions


async def test_first_request_orders_system_opening_body_then_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_request())

    instructions = received[0][-1].instructions
    assert instructions is not None
    body = TREE.default.body.strip()
    assert body
    opening = instructions.index(TREE.system.strip().splitlines()[0])
    body_idx = instructions.index(body)
    catalog_idx = instructions.index(TREE.render("skill-catalog"))
    assert opening < body_idx < catalog_idx


async def test_primary_body_names_only_registered_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    infos: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_request())

    mentioned = set(re.findall(r"`([a-z][a-z0-9_]*)`", TREE.default.body))
    assert "load_skill" in mentioned
    registered = {t.name for t in infos[0].function_tools}
    named = mentioned - {skill.name for skill in TREE.skills}
    assert named <= registered, named - registered


async def test_study_instructions_reach_the_model_request_when_study_skill_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request(skills=["study"]))

    assert received
    instructions = received[0][-1].instructions
    assert "check_study" in instructions
    assert "submit_bundle" in instructions


async def test_study_instructions_absent_in_light_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The study body stays off without the skill, even with a project."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request())

    assert received
    instructions = received[0][-1].instructions
    assert "check_study" not in instructions
    assert "submit_bundle" not in instructions


async def test_unknown_skill_is_dropped_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A stale skill name runs as if the request had no skills."""
    received: list[list] = []
    infos: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        infos.append(info)
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    with caplog.at_level(logging.WARNING, logger="pypsa_app.backend.agent.loop"):
        events = await collect_events(_request(skills=["gone"]))

    assert "submit_bundle" not in received[0][-1].instructions
    assert "submit_bundle" not in {t.name for t in infos[0].function_tools}
    assert isinstance(events[-1], UsageEvent)
    record = next(r for r in caplog.records if r.levelno == logging.WARNING)
    assert record.session_id == str(SESSION_ID)
    assert record.skill == "gone"


async def test_loop_drops_an_invoked_skill_the_tree_does_not_carry() -> None:
    request = _request(skills=["study", "gone"], invoked_skills=["study", "gone"])
    deps = turn_deps(
        request, CallSurface(LocalExecutor("pixi", WorkdirLocks()), DisabledEnvs())
    )
    assert deps.skills == {"study"}
    assert deps.invoked_skills == frozenset({"study"})


def test_turn_deps_carry_no_exec_without_the_turns_exec_config() -> None:
    surface = CallSurface(LocalExecutor("pixi", WorkdirLocks()), DisabledEnvs())

    assert turn_deps(make_turn(exec=None), surface).exec is None


def test_turn_deps_carry_no_exec_without_a_call_surface() -> None:
    assert turn_deps(make_turn(exec=EXEC_CONFIG), None).exec is None


def test_turn_deps_exec_wraps_the_config_and_the_surface() -> None:
    surface = CallSurface(LocalExecutor("pixi", WorkdirLocks()), DisabledEnvs())

    deps = turn_deps(make_turn(exec=EXEC_CONFIG), surface)

    assert deps.exec is not None
    assert deps.exec.config == EXEC_CONFIG
    assert deps.exec.executor is surface.executor
    assert deps.exec.envs is surface.envs


STUDY_TOOLS = {"settle_spec", "submit_bundle", "check_study"}


def _tool_names(info: AgentInfo) -> set[str]:
    return {t.name for t in info.function_tools}


async def test_load_skill_widens_the_next_request_in_the_same_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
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


async def test_request_skills_offer_study_tools_without_a_load_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    infos: list[AgentInfo] = []
    instructions: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        instructions.append(messages[-1].instructions or "")
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request(skills=["study"]))

    assert STUDY_TOOLS <= _tool_names(infos[0])
    assert TREE.skill("study").body.strip() in instructions[0]


async def test_load_skill_unknown_name_retries_and_keeps_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    infos: list[AgentInfo] = []
    retries: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="load_skill", json_args='{"skill": "nope"}')}
        else:
            retries.append(str(messages[-1].parts[0].content))
            yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request())

    assert "No skill named 'nope'. Known skills: study." in retries[0]
    assert not STUDY_TOOLS & _tool_names(infos[1])
    assert "load_skill" in _tool_names(infos[1])


async def test_load_skill_twice_is_a_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    results: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        if len(messages) < 4:
            yield {0: DeltaToolCall(name="load_skill", json_args='{"skill": "study"}')}
        else:
            results.append(str(messages[-1].parts[0].content))
            yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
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

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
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

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request())

    assert len(infos) == 2
    assert len(infos[1].function_tools) > 0
    assert "end your reply" not in instructions[1]
    assert "Tools are off" not in instructions[1]


async def test_monitor_instructions_reach_the_model_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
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


async def test_monitor_instructions_empty_without_a_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No `monitors` block on the request renders no monitor instructions."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_request())

    assert received
    instructions = received[0][-1].instructions
    assert "Armed monitors" not in instructions
    assert "Since your last turn" not in instructions


async def test_usage_carries_cache_token_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_build_model(
        monkeypatch, TestModel(call_tools=[], custom_output_text="Hello there")
    )
    events = await collect_events(_request())

    usage = of(events, UsageEvent)[0]
    assert usage.cache_read_tokens == 0
    assert usage.cache_write_tokens == 0


RID = uuid.UUID("8a3a2e6e-0000-0000-0000-000000000000")


def _ref_parts(events: list) -> list[ReportRefPart]:
    """The report-ref parts the events add."""
    return [e.part for e in of(events, NewPart) if isinstance(e.part, ReportRefPart)]


def _touched(events: list) -> list:
    return of(events, ToolResultEvent)[0].touched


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
    assert "not found" in of(events, ToolResultEvent)[0].summary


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

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_request())

    assert not _ref_parts(events)
    summary = of(events, ToolResultEvent)[0].summary
    assert "current" in summary
    assert "server copy" in summary


async def test_snakemake_execute_yields_a_tool_result(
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

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    assert of(events, ToolResultEvent)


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

    assert of(events, ToolResultEvent)[0].touched == ["runs"]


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

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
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

    result = of(events, ToolResultEvent)[0]
    assert detail in result.summary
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

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(request)

    result = of(events, ToolResultEvent)[0]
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

    result = of(events, ToolResultEvent)[0]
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

    result = of(events, ToolResultEvent)[0]
    assert str(RUN_ID) in result.summary


async def test_snakemake_dry_run_yields_a_tool_result(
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

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request(project))

    assert of(events, ToolResultEvent)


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
        charts_tools,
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

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(request)

    charts = [e.part for e in of(events, NewPart) if isinstance(e.part, ChartPart)]
    assert route.called
    assert len(charts) == 1
    created = charts[0]
    assert created.definition == ChartDefinition.model_validate(definition)
    assert created.project_id == PROJECT_ID
    assert created.title == "Capacity mix"
    assert created.directive == directive
    assert "lint" not in created.model_dump()


async def test_provider_error_becomes_error_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stream_boom(messages, info: AgentInfo):
        msg = "rate limited"
        raise RuntimeError(msg)
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_boom))
    events = await collect_events(_request())
    failure = of(events, FailureEvent)[0]
    assert events[-1] == failure
    assert failure.message == GENERIC_FAILURE
    assert not of(events, DoneEvent)


async def test_provider_http_error_event_carries_its_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stream_refused(messages, info: AgentInfo):
        raise ModelHTTPError(
            status_code=401, model_name="llama3", body={"error": "bad key"}
        )
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_refused))
    events = await collect_events(_request())

    error = of(events, FailureEvent)[0]
    assert error.kind == "provider"
    assert error.status == 401
    assert error.message == "The model provider refused the request (HTTP 401)."


async def test_a_429_becomes_the_rate_limit_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stream_limited(messages, info: AgentInfo):
        raise ModelHTTPError(
            status_code=429,
            model_name="llama3",
            body={"error": {"message": "cooldown"}},
        )
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_limited))
    events = await collect_events(_request())

    error = of(events, FailureEvent)[0]
    assert error.message == RATE_LIMITED
    assert error.status == 429


async def test_a_long_provider_message_is_cut_to_500_characters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stream_refused(messages, info: AgentInfo):
        raise ModelHTTPError(
            status_code=400, model_name="llama3", body={"error": {"message": "x" * 900}}
        )
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_refused))
    events = await collect_events(_request())

    assert of(events, FailureEvent)[0].message == "x" * 500


@pytest.mark.parametrize(
    "body",
    [{"message": "model not allowed"}, {"error": {"message": "model not allowed"}}],
)
async def test_provider_http_error_event_carries_the_providers_message(
    monkeypatch: pytest.MonkeyPatch,
    body: dict,
) -> None:
    async def stream_refused(messages, info: AgentInfo):
        raise ModelHTTPError(status_code=400, model_name="llama3", body=body)
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_refused))
    events = await collect_events(_request())

    assert of(events, FailureEvent)[0].message == "model not allowed"


async def test_non_http_provider_failure_event_has_null_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stream_boom(messages, info: AgentInfo):
        msg = "connection reset"
        raise RuntimeError(msg)
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_boom))
    events = await collect_events(_request())

    error = of(events, FailureEvent)[0]
    assert error.kind == "provider"
    assert error.status is None
    assert error.message == GENERIC_FAILURE
    assert "connection reset" not in error.message


async def test_unreachable_endpoint_becomes_error_event() -> None:
    request = make_turn(
        # Port 9 is unassigned locally, so the connection fails fast.
        roles={"chat": ModelConfig(model="llama3", base_url="http://127.0.0.1:9/v1")},
    )
    events = await collect_events(request)
    assert isinstance(events[-1], FailureEvent)
    assert events[-1].message == GENERIC_FAILURE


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

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    assert len(received_info) == 2
    assert len(received_info[0].function_tools) > 0
    assert received_info[1].function_tools == []
    instructions = received_messages[1][-1].instructions or ""
    assert (
        f"Tools are off for the rest of this turn: monitor {MONITOR_ID} armed on run "
        "config.yaml. Tell the user what is running and end your reply."
    ) in instructions
    assert len(tool_calls(events)) == 1
    assert isinstance(events[-1], UsageEvent)


async def test_tool_call_budget_exhausted_yields_budget_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model that keeps calling a tool forever hits the per-turn budget
    instead of looping past it, and the stream reports why."""
    _stub_networks(monkeypatch)

    async def stream_model(messages, info: AgentInfo):
        yield {0: DeltaToolCall(name="list_networks", json_args="{}")}

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    assert len(tool_calls(events)) == 25
    error = of(events, FailureEvent)[0]
    assert error == FailureEvent(
        kind="budget", message="Tool-call budget of 25 exhausted for this turn"
    )
    assert events[-1] == error
    # The 25 tool calls the model made before hitting the budget must still
    # land in history and usage, not vanish with the exhausted run.
    [history] = of(events, History)
    assert history.messages
    [usage] = of(events, UsageEvent)
    assert events.index(history) < events.index(usage) < events.index(error)


async def test_tree_request_budget_exhausted_yields_budget_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model that keeps requesting past the tree budget ends the turn with a
    `budget` error naming the request budget, after usage."""
    monkeypatch.setattr("pypsa_app.backend.agent.deps.TREE_REQUEST_BUDGET", 3)
    _stub_networks(monkeypatch)

    async def stream_model(messages, info: AgentInfo):
        yield {0: DeltaToolCall(name="list_networks", json_args="{}")}

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    error = of(events, FailureEvent)[0]
    assert events.index(of(events, UsageEvent)[0]) < events.index(error)
    assert error.kind == "budget"
    assert "Request budget of 3" in error.message
    assert events[-1] == error
    assert not of(events, DoneEvent)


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
