"""The loop translates a PydanticAI run into the SSE event protocol."""

import json
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.test import TestModel

from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.diagnostician import DIAGNOSTICIAN
from pypsa_app.backend.agent.effects import touched
from pypsa_app.backend.agent.loop import (
    GENERIC_FAILURE,
    RATE_LIMITED,
    failure_message,
    turn_deps,
)
from pypsa_app.backend.agent.results_analyst import results_agent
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
from pypsa_app.backend.schemas.agent import ReportRefPart
from pypsa_app.backend.schemas.turn import (
    ArmedMonitor,
    ModelConfig,
    MonitorContext,
    ProjectDirInfo,
    RecordedEntry,
    Stage,
    TextEntry,
)
from pypsa_app.backend.schemas.turn_events import (
    DoneEvent,
    FailureEvent,
    TextDeltaEvent,
    ToolResultEvent,
    UsageEvent,
)
from pypsa_app.backend.services.agent import (
    bundle_actions,
    turn_actions,
    workdir_actions,
)
from pypsa_app.backend.services.agent.errors import ReportConflictError
from pypsa_app.backend.services.agent.handover import HANDOVER_LINE
from pypsa_app.backend.services.agent.results import (
    AgentBundleStageResponse,
    AgentBundleSubmitResponse,
    AgentNetworkListed,
    AgentReportResponse,
    AgentReportSaved,
    AgentSharedResources,
    AgentWorkflowClonedResponse,
)
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.agent.turn_sink import History, NewPart, ToolReturn
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from runner.percall.executor import ExecResult, LocalExecutor
from runner.percall.models import ExecConfig
from tests.helpers.agent import collect_events, make_turn, of, tool_calls
from tests.helpers.agent_services import stub_service
from tests.helpers.prompts import (
    BOB_INSTRUCTIONS,
    LANDING_HEADING,
    STUDY_CORE,
    STUDY_STAGES,
)


class _RecordingExecutor:
    """Records every run call and returns a canned success result."""

    shadows_app_dir = False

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
    skill: str | None = "study",
    skills: list[str] | None = None,
    monitors: MonitorContext | None = None,
    study_type: str | None = None,
    invoked_skills: list[str] | None = None,
) -> TurnInput:
    """A turn with the study skill in effect by default; `skill=None` is
    Bob's plain turn, `skills` names the set outright."""
    return make_turn(
        session_id=SESSION_ID,
        user_id=USER_ID,
        project_id=PROJECT_ID,
        prompt=prompt,
        history=history or [],
        instructions=instructions,
        skills=skills if skills is not None else ([skill] if skill else []),
        study_type=study_type,
        invoked_skills=invoked_skills or [],
        monitors=monitors or MonitorContext(),
        roles=CHAT,
    )


def _exec_request(
    project: ProjectDirInfo | None = None,
    stage: Stage = "post-oracle",
    skill: str | None = "study",
    skills: list[str] | None = None,
    prompt: str = "run the workflow",
    **fields: Any,
) -> TurnInput:
    """A study turn with exec and a project; post-oracle, where the exec
    tools show."""
    return make_turn(
        session_id=SESSION_ID,
        user_id=USER_ID,
        project_id=PROJECT_ID,
        prompt=prompt,
        skills=skills if skills is not None else ([skill] if skill else []),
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
            workdir=f"/nonexistent/projects/{PROJECT_ID}",
            stage=stage,
        ),
        **fields,
    )


RUN_ID = uuid.UUID("8a3a2e6e-0000-0000-0000-000000000000")
MONITOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
NETWORKS = [
    AgentNetworkListed(path="results/a.record", name="scenario-a", solved=False)
]


def _stub_networks(monkeypatch: pytest.MonkeyPatch):
    return stub_service(monkeypatch, workdir_actions, "list_networks", returns=NETWORKS)


async def test_plain_text_turn() -> None:
    with agent.override(
        model=TestModel(call_tools=[], custom_output_text="Hello there")
    ):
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

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(_exec_request())

    calls = tool_calls(events)
    assert [c.name for c in calls] == ["list_networks"]
    results = of(events, ToolResultEvent)
    assert [r.id for r in results] == [calls[0].id]
    assert results[0].touched == touched("list_networks")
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

    with agent.override(model=FunctionModel(stream_function=stream_model)):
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

    with agent.override(model=FunctionModel(stream_function=stream_model)):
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


async def test_invalid_recorded_history_yields_a_failure_and_no_done() -> None:
    request = _request(history=[RecordedEntry(messages=[{"not": "a valid message"}])])

    events = await collect_events(request)

    assert [f.kind for f in of(events, FailureEvent)] == ["provider"]
    assert isinstance(events[-1], FailureEvent)
    assert not of(events, DoneEvent)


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


async def test_the_tile_reaches_the_model_request_before_the_sessions_own() -> None:
    """The tile block sits between the study method and the session's own
    text, on the consultant as on Bob."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = _request(instructions="Answer in French.", study_type="storage-dispatch")
    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(request)

    text = received[0][-1].instructions
    assert "'Storage dispatch' tile" in text
    assert text.index("'Storage dispatch' tile") < text.index("Answer in French.")


async def test_missing_session_instructions_do_not_break_the_request() -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_request())

    assert received
    assert received[0][-1].instructions is not None


async def test_the_research_dispatches_reach_the_model_request() -> None:
    """The consultant is told to scope through the scoper, never from memory."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_request())

    assert received
    instructions = received[0][-1].instructions
    assert "scope_question" in instructions
    assert "research_policy" in instructions
    assert "never from memory" in instructions


async def test_bobs_instructions_and_the_skill_catalog_reach_every_request() -> None:
    """The root prose and pydantic-ai's skill catalog are always on."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_request())
        await collect_events(_exec_request())

    assert len(received) == 2
    for messages in received:
        assert "You are Bob" in messages[-1].instructions
        assert "playground" in messages[-1].instructions
    # Every turn carries its project now, so the project-less chat block
    # never reaches a real request.
    assert "nothing runs" not in received[0][-1].instructions
    assert "nothing runs" not in received[1][-1].instructions


async def test_study_instructions_reach_the_model_request_at_the_projects_stage() -> (
    None
):
    """A scoping turn reads the core and the scoping block, not the later ones."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_exec_request(stage="scoping", skill="study"))

    assert received
    instructions = received[0][-1].instructions
    assert STUDY_CORE.strip() in instructions
    assert STUDY_STAGES["scoping"].strip() in instructions
    assert STUDY_STAGES["pre-bundle"].strip() not in instructions
    assert "submit_bundle" not in instructions


async def test_a_pre_bundle_turn_reads_the_pre_bundle_block() -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_exec_request(stage="pre-bundle", skill="study"))

    instructions = received[0][-1].instructions
    assert STUDY_STAGES["pre-bundle"].strip() in instructions
    assert STUDY_STAGES["scoping"].strip() not in instructions
    assert "submit_bundle" in instructions


async def test_a_turn_outside_the_study_is_bobs() -> None:
    """Without the study skill the turn runs Bob, not the consultant: Bob's
    stub instructions, the session's own, and none of the interview."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = _exec_request(skill=None, instructions="Answer in German.")
    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(request)

    assert received
    instructions = received[0][-1].instructions
    assert BOB_INSTRUCTIONS.strip("\n") in instructions
    assert LANDING_HEADING in instructions
    # Only pydantic-ai's skill catalog follows the session's own text.
    assert "Answer in German." in instructions
    assert "A project session runs as a structured interview" not in instructions
    assert "check_specs" not in instructions
    assert "submit_bundle" not in instructions
    assert isinstance(events[-1], UsageEvent)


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

    assert received
    instructions = received[0][-1].instructions
    assert "You are Bob" in instructions
    # The study body would carry submit_bundle; the default agent's does not.
    assert "submit_bundle" not in instructions
    assert "submit_bundle" not in {t.name for t in infos[0].function_tools}
    assert not of(events, FailureEvent)
    assert isinstance(events[-1], UsageEvent)
    record = next(r for r in caplog.records if r.levelno == logging.WARNING)
    assert record.session_id == str(SESSION_ID)
    assert record.skill == "gone"


async def test_loop_drops_an_invoked_skill_the_tree_does_not_carry() -> None:
    request = _request(skills=["study", "gone"], invoked_skills=["study", "gone"])
    deps = turn_deps(request, executor=LocalExecutor(), registry=BackendRegistry())
    assert deps.skills == {"study"}
    assert deps.invoked_skills == frozenset({"study"})


STUDY_TOOLS = {"write_artifact", "submit_bundle", "check_specs"}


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
        await collect_events(_exec_request(skill=None))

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
        await collect_events(_exec_request(skill=None))

    assert "No skill named 'nope'. Known skills: playground, study." in retries[0]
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
        await collect_events(_exec_request(skill=None))

    assert "'already': True" in results[0]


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
    assert "Armed monitors, already waking this session, never re-arm one:" in (
        instructions
    )
    assert "one `get_run_status` read per turn" in instructions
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

    usage = of(events, UsageEvent)[0]
    assert usage.cache_read_tokens == 0
    assert usage.cache_write_tokens == 0


RID = uuid.UUID("8a3a2e6e-0000-0000-0000-000000000000")


def _ref_parts(events: list) -> list[ReportRefPart]:
    """The report-ref parts the events add."""
    return [e.part for e in of(events, NewPart) if isinstance(e.part, ReportRefPart)]


def _touched(events: list) -> list:
    return of(events, ToolResultEvent)[0].touched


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
            report_id=RID,
            name="Project report",
            updated_at=datetime(2024, 1, 1, tzinfo=UTC),
        ),
    )
    events = await _report_turn([("save_report", {"markdown": "## A\nx"})])
    refs = _ref_parts(events)
    assert len(refs) == 1
    assert refs[0].report_id == RID
    assert refs[0].name == "Project report"
    assert _touched(events) == ["project-contents", "reports"]


async def test_edit_report_emits_report_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "edit_report_action",
        returns=AgentReportResponse(
            report_id=RID,
            name="Project report",
            markdown="y",
            updated_at=datetime(2024, 1, 1, tzinfo=UTC),
        ),
    )
    events = await _report_turn(
        [("edit_report", {"old_string": "", "new_string": "y"})]
    )
    refs = _ref_parts(events)
    assert len(refs) == 1
    assert refs[0].report_id == RID
    assert refs[0].name == "Project report"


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

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(_request())

    assert not _ref_parts(events)
    summary = of(events, ToolResultEvent)[0].summary
    assert "current" in summary
    assert "server copy" in summary


async def test_submit_bundle_emits_no_run_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """submit_bundle stages, dry-runs through the turn's executor, then
    dispatches; the created run reaches the model, never a run-created event."""
    shared = AgentSharedResources(policy="base")
    staged = AgentBundleStageResponse(
        submission=1,
        model="pypsa-eur",
        configfile=".pypsa-app/sessions/s1/runs/1/config.yaml",
        scenarios_file=".pypsa-app/sessions/s1/runs/1/scenarios.yaml",
        run_names=["study"],
        targets=["results/x.nc"],
        snakemake_args=["--workflow-profile", "none", "results/x.nc"],
        shared_resources=shared,
        manifest_path="runs/1/manifest.json",
        bundle_sha256="ab" * 32,
    )
    stub_service(monkeypatch, bundle_actions, "stage_session_bundle", returns=staged)
    stub_service(
        monkeypatch,
        bundle_actions,
        "submit_session_bundle",
        returns=AgentBundleSubmitResponse(
            submission=1,
            model="pypsa-eur",
            run_id=RUN_ID,
            name="bundle-s1",
            status=RunStatus.QUEUED,
            configfile=staged.configfile,
            scenarios_file=staged.scenarios_file,
            run_names=staged.run_names,
            targets=staged.targets,
            shared_resources=shared,
            manifest_path=staged.manifest_path,
            monitor_id=MONITOR_ID,
        ),
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="submit_bundle", json_args="{}")}
        else:
            yield "Bundle dispatched."

    executor = _RecordingExecutor()
    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = await collect_events(
            _exec_request(project=_diagnose_project(tmp_path), skills=["study"]),
            executor=executor,
        )

    result = of(events, ToolResultEvent)[0]
    assert str(RUN_ID) in result.summary
    # The dispatch touches the runs the chat lists, nothing announces it apart.
    assert "runs" in result.touched
    (dry_run,) = executor.calls
    assert dry_run[:4] == ["pixi", "run", "snakemake", "-n"]


def _diagnose_project(tmp_path: Path) -> ProjectDirInfo:
    """A post-oracle project on a real workdir, where diagnose_run shows."""
    return ProjectDirInfo(
        project_id=str(PROJECT_ID),
        workflow_url="http://repo",
        workdir=str(tmp_path),
        stage="post-oracle",
    )


async def _consultant_dispatches_diagnose(messages, info: AgentInfo):
    """Consultant script: dispatch the diagnostician once, then answer."""
    if len(messages) == 1:
        args = json.dumps({"run_id": str(RUN_ID)})
        yield {0: DeltaToolCall(name="diagnose_run", json_args=args)}
    else:
        yield "done"


async def _diagnostician_runs_shell(messages, info: AgentInfo):
    """Diagnostician script: run one shell command, then return a diagnosis.

    The injected executor is only reached through the diagnostician subagent's
    run_shell, so driving it end-to-end is how the loop's `executor=` seam is
    exercised.
    """
    for message in reversed(messages):
        for part in getattr(message, "parts", []):
            if isinstance(part, ToolReturnPart) and part.tool_name == "run_shell":
                tool = info.output_tools[0].name
                args = json.dumps(
                    {
                        "run_id": str(RUN_ID),
                        "cause": "checked",
                        "plain_summary": "Looked.",
                    }
                )
                yield {0: DeltaToolCall(name=tool, json_args=args)}
                return
    args = json.dumps({"command": "echo hi"})
    yield {0: DeltaToolCall(name="run_shell", json_args=args)}


class _RunView:
    """A stand-in run view: the tools read only its JSON dump."""

    def __init__(self, body: dict[str, Any]) -> None:
        self.body = body

    def model_dump(self, mode: str = "python") -> dict[str, Any]:
        return dict(self.body)


async def test_turn_events_uses_the_injected_executor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`executor=` overrides TurnDeps' default LocalExecutor for the whole turn."""
    stub_service(
        monkeypatch,
        turn_actions,
        "session_run_view",
        returns=_RunView({"run_id": str(RUN_ID), "status": "FAILED"}),
    )
    executor = _RecordingExecutor()
    request = _exec_request(_diagnose_project(tmp_path))

    with (
        agent.override(
            model=FunctionModel(stream_function=_consultant_dispatches_diagnose)
        ),
        DIAGNOSTICIAN.agent.override(
            model=FunctionModel(stream_function=_diagnostician_runs_shell)
        ),
    ):
        await collect_events(request, executor=executor)

    assert executor.calls == [["/bin/sh", "-c", "echo hi"]]


async def test_provider_error_becomes_error_event() -> None:
    async def stream_boom(messages, info: AgentInfo):
        msg = "rate limited"
        raise RuntimeError(msg)
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    with agent.override(model=FunctionModel(stream_function=stream_boom)):
        events = await collect_events(_request())
    failure = of(events, FailureEvent)[0]
    assert events[-1] == failure
    assert failure.message == GENERIC_FAILURE
    assert not of(events, DoneEvent)


async def test_provider_http_error_event_carries_its_status() -> None:
    async def stream_refused(messages, info: AgentInfo):
        raise ModelHTTPError(
            status_code=401, model_name="llama3", body={"error": "bad key"}
        )
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    with agent.override(model=FunctionModel(stream_function=stream_refused)):
        events = await collect_events(_request())

    error = of(events, FailureEvent)[0]
    assert error.kind == "provider"
    assert error.status == 401
    assert error.message == "The provider returned 401 for llama3: bad key"


async def test_a_429_becomes_the_rate_limit_sentence() -> None:
    async def stream_limited(messages, info: AgentInfo):
        raise ModelHTTPError(
            status_code=429,
            model_name="llama3",
            body={"error": {"message": "cooldown"}},
        )
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    with agent.override(model=FunctionModel(stream_function=stream_limited)):
        events = await collect_events(_request())

    error = of(events, FailureEvent)[0]
    assert error.message == RATE_LIMITED
    assert error.status == 429


async def test_a_long_provider_message_is_cut_to_500_characters() -> None:
    async def stream_refused(messages, info: AgentInfo):
        raise ModelHTTPError(
            status_code=400, model_name="llama3", body={"error": {"message": "x" * 900}}
        )
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    with agent.override(model=FunctionModel(stream_function=stream_refused)):
        events = await collect_events(_request())

    message = of(events, FailureEvent)[0].message
    assert message.startswith("The provider returned 400 for llama3: xxx")
    assert len(message) == 500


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

    assert of(events, FailureEvent)[0].message == (
        "The provider returned 400 for llama3: model not allowed"
    )


async def test_non_http_provider_failure_event_has_null_status() -> None:
    async def stream_boom(messages, info: AgentInfo):
        msg = "connection reset"
        raise RuntimeError(msg)
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    with agent.override(model=FunctionModel(stream_function=stream_boom)):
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


async def _bob_dispatches_analysis(messages, info: AgentInfo):
    """Bob's script on the handover resume: analyse the run once, then answer."""
    if len(messages) == 1:
        args = json.dumps({"run_id": str(RUN_ID)})
        yield {0: DeltaToolCall(name="analyse_results", json_args=args)}
    else:
        yield "The charts are in the chat."


def _analyst_returns_brief(messages, info: AgentInfo) -> ModelResponse:
    """Results analyst script: the brief straight away, no charts drawn."""
    tool = next(t.name for t in info.output_tools if t.name.endswith("ResultsBrief"))
    return ModelResponse(
        parts=[
            ToolCallPart(
                tool_name=tool,
                args={
                    "run_id": str(RUN_ID),
                    "primary_scenario": "study",
                    "plain_summary": "One scenario, solved.",
                },
            )
        ]
    )


async def test_bobs_resume_turn_after_a_handover_dispatches_the_results_analyst(
    tmp_path: Path,
) -> None:
    """The plumbing of the handover sweep: Bob's turn on the resume event has
    `analyse_results`, the dispatch runs the analyst and its brief comes back.
    Whether the model chooses to dispatch is the prompt's business, scripted here.
    """
    request = _exec_request(
        _diagnose_project(tmp_path),
        skill=None,
        prompt=(
            f"Run {RUN_ID} finished with status completed.\n"
            "Imported networks: study (n1)\n\n"
            "Bundle verdict: pass\n" + HANDOVER_LINE.format(names="study: study (n1)")
        ),
        history=[TextEntry(role="user", content="Let us study offshore wind.")],
    )

    with (
        agent.override(model=FunctionModel(stream_function=_bob_dispatches_analysis)),
        results_agent.override(model=FunctionModel(_analyst_returns_brief)),
    ):
        events = await collect_events(request)

    (call,) = [c for c in tool_calls(events) if c.name == "analyse_results"]
    assert call.args == {"run_id": str(RUN_ID)}
    returned = next(e for e in of(events, ToolReturn) if e.id == call.id)
    assert returned.result["primary_scenario"] == "study"
    assert isinstance(events[-1], UsageEvent)


def test_failure_message_digs_the_reason_out_of_a_proxied_refusal() -> None:
    """The codex proxy wraps the upstream's JSON as a string under `detail`;
    the line names the model, the status and the upstream's own reason."""
    exc = ModelHTTPError(
        400,
        "gpt-5.4",
        {
            "message": "ChatGPT API error: 400",
            "type": "upstream_error",
            "detail": '{"detail":"The \'gpt-5.4\' model is not supported."}',
        },
    )

    assert failure_message(exc) == (
        "The provider returned 400 for gpt-5.4: The 'gpt-5.4' model is not supported."
    )


def test_failure_message_reads_an_openai_style_error_body() -> None:
    exc = ModelHTTPError(
        404, "gone-model", {"error": {"message": "No such model", "code": "x"}}
    )

    assert failure_message(exc) == (
        "The provider returned 404 for gone-model: No such model"
    )


def test_failure_message_without_a_body_or_for_other_failures() -> None:
    """A bodiless refusal still names status and model; anything that is not
    a provider's HTTP answer is the generic sentence, never its internals."""
    bodiless = failure_message(ModelHTTPError(502, "m"))
    assert bodiless == "The provider returned 502 for m"
    assert failure_message(ModelAPIError("m", "Connection error.")) == GENERIC_FAILURE
    assert failure_message(ValueError("boom")) == GENERIC_FAILURE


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

    with agent.override(model=FunctionModel(stream_function=stream_model)):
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
