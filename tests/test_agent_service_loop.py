"""The loop translates a PydanticAI run into the SSE event protocol."""

import json
import logging
import re
from pathlib import Path

import httpx
import pytest
import respx
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.test import TestModel

from agent.context import TREE
from agent.loop import turn_events, turn_sse
from agent.tools import agent
from agent_contract.errors import ErrorCode
from agent_contract.schemas import (
    AppConfig,
    ArmedMonitor,
    ModelConfig,
    MonitorContext,
    ProjectDirInfo,
    RecordedEntry,
    TextEntry,
    TurnRequest,
)
from runner.percall.executor import ExecResult
from runner.percall.models import ExecConfig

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
        readonly_paths=(),
        stage=None,
        workdir_readonly=False,
        writable_paths=(),
    ):
        self.calls.append(argv)
        return ExecResult(
            stdout="ok", stderr="", exit_code=0, truncated=False, timed_out=False
        )


def _request(
    prompt: str = "list my networks",
    history: list | None = None,
    instructions: str | None = None,
    skills: list[str] | None = None,
    monitors: MonitorContext | None = None,
) -> TurnRequest:
    return TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt=prompt,
        history=history or [],
        instructions=instructions,
        skills=skills or [],
        monitors=monitors,
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
    )


def _exec_request(
    project: ProjectDirInfo | None = None, skills: list[str] | None = None
) -> TurnRequest:
    return TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="run the workflow",
        skills=skills or [],
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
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
            project_id="dead0000-0000-0000-0000-000000000000",
            workflow_url="http://repo",
            workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
            stage="pre-bundle",
        ),
    )


def _parse(events: list[str]) -> list[tuple[str, dict]]:
    """Decode the SSE frames `turn_sse` emits for the HTTP service."""
    parsed = []
    for chunk in events:
        lines = chunk.strip().splitlines()
        name = lines[0].removeprefix("event: ")
        data = json.loads(lines[1].removeprefix("data: "))
        parsed.append((name, data))
    return parsed


# Per-run identifiers the `history` event carries from PydanticAI: they are
# freshly minted on every run, so two independent runs never match on them.
_VOLATILE_KEYS = frozenset({"timestamp", "run_id", "conversation_id"})


def _stable(value: object) -> object:
    """Drop the per-run identifier keys so two independent runs compare equal.

    Everything else in the stream (event order, parts, tool ids, usage,
    instructions) stays in the comparison; only the freshly minted per-run
    identifiers are removed.
    """
    if isinstance(value, dict):
        return {k: _stable(v) for k, v in value.items() if k not in _VOLATILE_KEYS}
    if isinstance(value, tuple):
        return tuple(_stable(v) for v in value)
    if isinstance(value, list):
        return [_stable(v) for v in value]
    return value


@respx.mock
async def test_turn_sse_frames_the_same_events() -> None:
    # Pin TestModel to a single tool and mock its back channel: calling every
    # exposed tool runs them concurrently, so their tool-result events arrive in
    # a nondeterministic order that diverges between the two independent runs.
    respx.get("http://app:8000/api/v1/agent/networks").mock(
        return_value=httpx.Response(200, json=[{"id": "n1", "name": "scenario-a"}])
    )
    with agent.override(
        model=TestModel(call_tools=["list_networks"], custom_output_text="hello")
    ):
        framed = [e async for e in turn_sse(_request())]
        plain = [e async for e in turn_events(_request())]
    assert all(chunk.endswith("\n\n") for chunk in framed)
    assert _stable(_parse(framed)) == _stable(plain)


@respx.mock
async def test_plain_text_turn() -> None:
    with agent.override(
        model=TestModel(call_tools=[], custom_output_text="Hello there")
    ):
        events = [e async for e in turn_events(_request())]
    names = [n for n, _ in events]
    assert names[-1] == "done"
    text_deltas = [d for n, d in events if n == "text-delta"]
    assert len(text_deltas) > 1
    text = "".join(d.get("delta", "") for d in text_deltas)
    assert text == "Hello there"
    assert any(n == "usage" for n, _ in events)


@respx.mock
async def test_tool_call_turn_emits_tool_events() -> None:
    respx.get("http://app:8000/api/v1/agent/networks").mock(
        return_value=httpx.Response(200, json=[{"id": "n1", "name": "scenario-a"}])
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="list_networks", json_args="{}")}
        else:
            yield "You have one network."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_request())]

    names = [n for n, _ in events]
    assert "tool-call" in names
    assert "tool-result" in names
    tool_call = next(d for n, d in events if n == "tool-call")
    assert tool_call["name"] == "list_networks"


@respx.mock
async def test_tool_calling_turn_emits_one_history_event_with_call_and_return() -> None:
    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="list_networks", json_args="{}")}
        else:
            yield "You have one network."

    respx.get("http://app:8000/api/v1/agent/networks").mock(
        return_value=httpx.Response(200, json=[{"id": "n1", "name": "scenario-a"}])
    )

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_request())]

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


@respx.mock
async def test_replaying_recorded_history_hands_tool_return_to_the_model() -> None:
    """A second turn replaying a RecordedEntry must see the prior tool call/return."""

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="list_networks", json_args="{}")}
        else:
            yield "You have one network."

    respx.get("http://app:8000/api/v1/agent/networks").mock(
        return_value=httpx.Response(200, json=[{"id": "n1", "name": "scenario-a"}])
    )

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        first_events = [e async for e in turn_events(_request())]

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
        [e async for e in turn_events(request)]

    assert received, "the second turn never reached the model"
    seen_parts = [part.part_kind for m in received[0] for part in m.parts]
    assert "tool-call" in seen_parts
    assert "tool-return" in seen_parts


@respx.mock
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
        [e async for e in turn_events(request)]

    assert received
    seen = received[0]
    # Two history messages plus the new prompt request.
    assert len(seen) == 3
    assert seen[0].parts[0].content == "earlier question"
    assert seen[1].parts[0].content == "earlier answer"
    assert seen[2].parts[0].content == "and then?"


@respx.mock
async def test_invalid_recorded_history_yields_error_and_single_done() -> None:
    request = _request(history=[RecordedEntry(messages=[{"not": "a valid message"}])])

    events = [e async for e in turn_events(request)]

    names = [n for n, _ in events]
    assert names.count("done") == 1
    assert "error" in names
    assert names[-1] == "done"


@respx.mock
async def test_session_instructions_reach_the_model_request() -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = _request(instructions="Answer in French.")
    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(request)]

    assert received
    assert "Answer in French." in received[0][-1].instructions


@respx.mock
async def test_missing_session_instructions_do_not_break_the_request() -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_request())]

    assert received
    assert received[0][-1].instructions is not None


@respx.mock
async def test_retrieval_discipline_reaches_the_model_request() -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_request())]

    assert received
    assert "Retrieval discipline" in received[0][-1].instructions


@respx.mock
async def test_root_instructions_reach_every_request() -> None:
    """The root prose and the skill catalog are always on."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_request())]
        [e async for e in turn_events(_exec_request())]

    assert len(received) == 2
    for messages in received:
        assert "PyPSA study consultant" in messages[-1].instructions
        assert "Skills you load yourself with `load_skill`" in messages[-1].instructions
        assert "- study:" in messages[-1].instructions


@respx.mock
async def test_first_request_orders_system_opening_body_then_catalog() -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_request())]

    instructions = received[0][-1].instructions
    assert instructions is not None
    body = TREE.default.body.strip()
    assert body
    opening = instructions.index(TREE.system.strip().splitlines()[0])
    body_idx = instructions.index(body)
    catalog_idx = instructions.index(TREE.render("skill-catalog"))
    assert opening < body_idx < catalog_idx


@respx.mock
async def test_primary_body_names_only_registered_tools() -> None:
    infos: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_request())]

    mentioned = set(re.findall(r"`([a-z][a-z0-9_]*)`", TREE.default.body))
    assert "load_skill" in mentioned
    registered = {t.name for t in infos[0].function_tools}
    named = mentioned - {skill.name for skill in TREE.skills}
    assert named <= registered, named - registered


@respx.mock
async def test_study_instructions_reach_the_model_request_when_study_skill_loaded() -> (
    None
):
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_exec_request(skills=["study"]))]

    assert received
    instructions = received[0][-1].instructions
    assert "check_artifacts" in instructions
    assert "submit_bundle" in instructions


@respx.mock
async def test_study_instructions_absent_in_light_mode() -> None:
    """The study body stays off without the skill, even with a project."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_exec_request())]

    assert received
    instructions = received[0][-1].instructions
    assert "check_artifacts" not in instructions
    assert "submit_bundle" not in instructions


@respx.mock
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
        caplog.at_level(logging.WARNING, logger="agent.loop"),
        agent.override(model=FunctionModel(stream_function=stream_model)),
    ):
        events = [e async for e in turn_events(_request(skills=["gone"]))]

    assert "submit_bundle" not in received[0][-1].instructions
    assert "submit_bundle" not in {t.name for t in infos[0].function_tools}
    assert events[-1] == ("done", {})
    record = next(r for r in caplog.records if r.levelno == logging.WARNING)
    assert record.session_id == "s1"
    assert record.skill == "gone"


STUDY_TOOLS = {"write_artifact", "submit_bundle", "check_artifacts"}


def _tool_names(info: AgentInfo) -> set[str]:
    return {t.name for t in info.function_tools}


@respx.mock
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
        [e async for e in turn_events(_exec_request())]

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


@respx.mock
async def test_request_skills_offer_study_tools_without_a_load_call() -> None:
    infos: list[AgentInfo] = []
    instructions: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        instructions.append(messages[-1].instructions or "")
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_exec_request(skills=["study"]))]

    assert STUDY_TOOLS <= _tool_names(infos[0])
    assert TREE.skill("study").body.strip() in instructions[0]


@respx.mock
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
        [e async for e in turn_events(_exec_request())]

    assert "No skill named 'nope'. Known skills: study." in retries[0]
    assert not STUDY_TOOLS & _tool_names(infos[1])
    assert "load_skill" in _tool_names(infos[1])


@respx.mock
async def test_load_skill_twice_is_a_noop() -> None:
    results: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        if len(messages) < 4:
            yield {0: DeltaToolCall(name="load_skill", json_args='{"skill": "study"}')}
        else:
            results.append(str(messages[-1].parts[0].content))
            yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_exec_request())]

    assert "'already': True" in results[0]


@respx.mock
async def test_halt_strips_the_load_tool_too() -> None:
    respx.post("http://app:8000/api/v1/agent/runs").mock(
        return_value=httpx.Response(
            201,
            json={"run_id": "r1", "status": "queued", "name": "c", "monitor_id": "m"},
        )
    )
    infos: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_exec_request())]

    assert "load_skill" in _tool_names(infos[0])
    assert infos[1].function_tools == []


@respx.mock
async def test_clone_workflow_does_not_halt_the_turn() -> None:
    """A clone in flight leaves tools on and tells the model nothing to end on."""
    respx.post("http://app:8000/api/v1/agent/workflow").mock(
        return_value=httpx.Response(
            202, json={"monitor_id": "mon-1", "task_id": "t1", "status": "cloning"}
        )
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
        [e async for e in turn_events(_exec_request())]

    assert len(infos) == 2
    assert len(infos[1].function_tools) > 0
    assert "end your reply" not in instructions[1]
    assert "Tools are off" not in instructions[1]


@respx.mock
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
        [e async for e in turn_events(request)]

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


@respx.mock
async def test_monitor_instructions_empty_without_a_context() -> None:
    """No `monitors` block on the request renders no monitor instructions."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_request())]

    assert received
    instructions = received[0][-1].instructions
    assert "Armed monitors" not in instructions
    assert "Since your last turn" not in instructions


@respx.mock
async def test_usage_carries_cache_token_counts() -> None:
    with agent.override(
        model=TestModel(call_tools=[], custom_output_text="Hello there")
    ):
        events = [e async for e in turn_events(_request())]

    usage = next(d for n, d in events if n == "usage")
    assert usage["cache_read_tokens"] == 0
    assert usage["cache_write_tokens"] == 0


RID = "8a3a2e6e-0000-0000-0000-000000000000"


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
        return [e async for e in turn_events(_request())]


@respx.mock
async def test_save_report_emits_report_ref() -> None:
    respx.post("http://app:8000/api/v1/agent/reports").mock(
        return_value=httpx.Response(
            201,
            json={"report_id": RID, "name": "Findings", "updated_at": "t", "ref": "x"},
        )
    )
    events = await _report_turn([("save_report", {"markdown": "## A\nx"})])
    refs = [d for n, d in events if n == "report-ref"]
    assert len(refs) == 1
    assert refs[0]["report_id"] == RID


@respx.mock
async def test_edit_report_emits_report_ref() -> None:
    respx.post("http://app:8000/api/v1/agent/reports/edit").mock(
        return_value=httpx.Response(
            200,
            json={
                "report_id": RID,
                "name": "Findings",
                "markdown": "y",
                "updated_at": "t",
                "ref": "x",
            },
        )
    )
    events = await _report_turn(
        [("edit_report", {"old_string": "", "new_string": "y"})]
    )
    refs = [d for n, d in events if n == "report-ref"]
    assert len(refs) == 1
    assert refs[0]["report_id"] == RID
    assert refs[0]["name"] == "Findings"


@respx.mock
async def test_edit_report_422_emits_no_report_ref() -> None:
    respx.post("http://app:8000/api/v1/agent/reports/edit").mock(
        return_value=httpx.Response(422, json={"detail": "Snippet not found."})
    )
    events = await _report_turn(
        [("edit_report", {"old_string": "q", "new_string": "y"})]
    )
    assert not [d for n, d in events if n == "report-ref"]
    result = next(d for n, d in events if n == "tool-result")
    assert "not found" in result["summary"]


@respx.mock
async def test_save_report_409_surfaces_current_and_emits_no_report_ref() -> None:
    respx.post("http://app:8000/api/v1/agent/reports").mock(
        return_value=httpx.Response(
            409,
            json={
                "detail": "The report changed since you read it.",
                "code": ErrorCode.REPORT_CONFLICT,
                "current": {
                    "report_id": "8a3a2e6e-0000-0000-0000-000000000000",
                    "name": "R",
                    "markdown": "server copy",
                    "updated_at": "2024-01-01T00:00:00",
                },
            },
        )
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"markdown": "mine", "updated_at": "stale"})
            yield {0: DeltaToolCall(name="save_report", json_args=args)}
        else:
            yield "Saved."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_request())]

    assert not [d for n, d in events if n == "report-ref"]
    result = next(d for n, d in events if n == "tool-result")
    assert "current" in result["summary"]
    assert "server copy" in result["summary"]


@respx.mock
async def test_snakemake_execute_emits_no_run_created() -> None:
    run_id = "8a3a2e6e-0000-0000-0000-000000000000"
    respx.post("http://app:8000/api/v1/agent/runs").mock(
        return_value=httpx.Response(
            201,
            json={
                "run_id": run_id,
                "status": "queued",
                "name": "run-x",
                "monitor_id": "mon-1",
            },
        )
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml", "execute": True})
            yield {0: DeltaToolCall(name="snakemake", json_args=args)}
        else:
            yield "Dispatched."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_exec_request())]

    names = [n for n, _ in events]
    assert "tool-result" in names
    assert "run-created" not in names


@respx.mock
async def test_run_config_emits_no_run_created() -> None:
    run_id = "8a3a2e6e-0000-0000-0000-000000000000"
    route = respx.post("http://app:8000/api/v1/agent/runs").mock(
        return_value=httpx.Response(
            201,
            json={
                "run_id": run_id,
                "status": "queued",
                "name": "config.yaml",
                "monitor_id": "mon-1",
            },
        )
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_exec_request())]

    assert route.called
    # The body carries every AgentRunCreate field, explicit None where unset:
    # run_config shares snakemake's dispatch helper, and the schema defaults
    # them the same way, so this is wire-equivalent to omitting them.
    assert json.loads(route.calls[0].request.content) == {
        "configfile": "config.yaml",
        "targets": None,
        "snakemake_args": None,
        "backend": None,
    }
    names = [n for n, _ in events]
    assert "run-created" not in names


_RUN_CREATED = {
    "run_id": "8a3a2e6e-0000-0000-0000-000000000000",
    "status": "queued",
    "name": "config.yaml",
    "monitor_id": "mon-1",
}


@respx.mock
async def test_run_config_posts_the_named_backend() -> None:
    route = respx.post("http://app:8000/api/v1/agent/runs").mock(
        return_value=httpx.Response(201, json=_RUN_CREATED)
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml", "backend": "zecm"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_exec_request())]

    assert json.loads(route.calls[0].request.content)["backend"] == "zecm"


@respx.mock
async def test_snakemake_execute_posts_the_named_backend() -> None:
    route = respx.post("http://app:8000/api/v1/agent/runs").mock(
        return_value=httpx.Response(201, json=_RUN_CREATED)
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
        [e async for e in turn_events(_exec_request())]

    assert json.loads(route.calls[0].request.content)["backend"] == "zecm"


@respx.mock
async def test_run_config_backend_refusal_is_an_error_result_without_a_halt() -> None:
    detail = "You don't have access to the requested backend"
    respx.post("http://app:8000/api/v1/agent/runs").mock(
        return_value=httpx.Response(403, json={"detail": detail})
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
        events = [e async for e in turn_events(_exec_request())]

    result = next(d for n, d in events if n == "tool-result")
    assert detail in result["summary"]
    # A halted turn strips every tool from the model's next request.
    assert "run_config" in tools_on_retry[0]


@respx.mock
async def test_run_config_available_without_exec_config() -> None:
    """run_config is gated on project presence only, so it works in light mode
    (no exec config) as well as study."""
    run_id = "8a3a2e6e-0000-0000-0000-000000000000"
    respx.post("http://app:8000/api/v1/agent/runs").mock(
        return_value=httpx.Response(
            201,
            json={
                "run_id": run_id,
                "status": "queued",
                "name": "config.yaml",
                "monitor_id": "mon-1",
            },
        )
    )
    project = ProjectDirInfo(
        project_id="dead0000-0000-0000-0000-000000000000",
        workflow_url="http://repo",
        workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
    )
    request = TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="run the workflow",
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        project=project,
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(request)]

    result = next(d for n, d in events if n == "tool-result")
    assert run_id in result["summary"]


@respx.mock
async def test_run_config_unknown_configfile_surfaces_error() -> None:
    respx.post("http://app:8000/api/v1/agent/runs").mock(
        return_value=httpx.Response(
            404, json={"detail": "workflow has no config/does-not-exist.yaml"}
        )
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config/does-not-exist.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "That config does not exist."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_exec_request())]

    names = [n for n, _ in events]
    assert "run-created" not in names
    result = next(d for n, d in events if n == "tool-result")
    assert "does-not-exist" in result["summary"]


@respx.mock
async def test_submit_bundle_emits_no_run_created() -> None:
    run_id = "8a3a2e6e-0000-0000-0000-000000000000"
    respx.post("http://app:8000/api/v1/agent/bundle/submit").mock(
        return_value=httpx.Response(
            201,
            json={
                "run_id": run_id,
                "name": "bundle-run-1",
                "status": "queued",
                "model": "pypsa-eur",
                "configfile": ".pypsa-app/sessions/s1/runs/1/config.yaml",
                "targets": ["results/networks/base_s.nc"],
                "manifest_path": ".pypsa-app/sessions/s1/runs/1/manifest.json",
                "monitor_id": "mon-1",
            },
        )
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="submit_bundle", json_args="{}")}
        else:
            yield "Bundle dispatched."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_exec_request(skills=["study"]))]

    result = next(d for n, d in events if n == "tool-result")
    assert run_id in result["summary"]
    names = [n for n, _ in events]
    assert "run-created" not in names


@respx.mock
async def test_snakemake_dry_run_emits_no_run_created() -> None:
    project = ProjectDirInfo(
        project_id="dead0000-0000-0000-0000-000000000000",
        workflow_url="http://repo",
        workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
    )
    respx.get(
        "http://app:8000/api/v1/projects/dead0000-0000-0000-0000-000000000000/workflow"
    ).mock(return_value=httpx.Response(200, json={"status": "absent"}))

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml", "execute": False})
            yield {0: DeltaToolCall(name="snakemake", json_args=args)}
        else:
            yield "Dry run done."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_exec_request(project))]

    names = [n for n, _ in events]
    assert "tool-result" in names
    assert "run-created" not in names


@respx.mock
async def test_turn_events_uses_the_injected_executor(tmp_path: Path) -> None:
    """`executor=` overrides TurnDeps' default LocalExecutor for the whole turn."""
    respx.get("http://app:8000/api/v1/agent/workdir/live-run").mock(
        return_value=httpx.Response(
            200,
            json={"run_id": None, "status": None, "name": None, "cancellable": False},
        )
    )
    project = ProjectDirInfo(
        project_id="dead0000-0000-0000-0000-000000000000",
        workflow_url="http://repo",
        workdir=str(tmp_path),
    )
    executor = _RecordingExecutor()

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"command": "echo hi"})
            yield {0: DeltaToolCall(name="run_shell", json_args=args)}
        else:
            yield "done"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_exec_request(project), executor=executor)]

    assert executor.calls == [["/bin/sh", "-c", "echo hi"]]


@respx.mock
async def test_turn_sse_forwards_the_injected_executor(tmp_path: Path) -> None:
    respx.get("http://app:8000/api/v1/agent/workdir/live-run").mock(
        return_value=httpx.Response(
            200,
            json={"run_id": None, "status": None, "name": None, "cancellable": False},
        )
    )
    project = ProjectDirInfo(
        project_id="dead0000-0000-0000-0000-000000000000",
        workflow_url="http://repo",
        workdir=str(tmp_path),
    )
    executor = _RecordingExecutor()

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"command": "echo hi"})
            yield {0: DeltaToolCall(name="run_shell", json_args=args)}
        else:
            yield "done"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_sse(_exec_request(project), executor=executor)]

    assert executor.calls == [["/bin/sh", "-c", "echo hi"]]


@respx.mock
async def test_attach_figure_emits_figure_event(tmp_path: Path) -> None:
    project_id = "dead0000-0000-0000-0000-000000000000"
    project_dir = tmp_path / "projects" / project_id
    project_dir.mkdir(parents=True)
    (project_dir / "chart.png").write_bytes(b"\x89PNG")

    respx.post("http://app:8000/api/v1/agent/figures").mock(
        return_value=httpx.Response(
            201,
            json={
                "figure_id": "aaaa1111.png",
                "name": "Chart",
                "caption": "",
                "media_type": "image/png",
            },
        )
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"path": "chart.png", "name": "Chart"})
            yield {0: DeltaToolCall(name="attach_figure", json_args=args)}
        else:
            yield "Here is the chart."

    request = TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="attach the chart",
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        exec=ExecConfig(
            python="python3",
            timeout=30,
            output_cap=4096,
            default_repo_url="http://repo",
            dryrun_timeout=300,
            report_run_timeout=600,
        ),
        project=ProjectDirInfo(
            project_id=project_id, workflow_url="http://repo", workdir=str(project_dir)
        ),
    )

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(request)]

    created = next(d for n, d in events if n == "figure")
    assert created["figure_id"] == "aaaa1111.png"
    assert created["name"] == "Chart"
    assert created["media_type"] == "image/png"


@respx.mock
async def test_render_plot_emits_plot_event() -> None:
    network_id = "22222222-3333-4444-5555-666666666666"
    directive = f'::plot{{kind="capacity_mix" network={network_id}}}'
    respx.post("http://app:8000/api/v1/plots/render").mock(
        return_value=httpx.Response(
            200,
            json={
                "kind": "capacity_mix",
                "network_id": network_id,
                "chart": "bar",
                "params": {},
                "option": {},
                "frame": {"columns": [], "rows": []},
                "frame_defaults": {
                    "title": "Capacity mix",
                    "subtitle": None,
                    "unit": None,
                },
                "directive": directive,
            },
        )
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"kind": "capacity_mix", "network": network_id})
            yield {0: DeltaToolCall(name="render_plot", json_args=args)}
        else:
            yield "Here is the chart."

    project = ProjectDirInfo(
        project_id="dead0000-0000-0000-0000-000000000000",
        workflow_url="http://repo",
        workdir="/nonexistent",
    )
    turn_request = TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="show me the capacity mix",
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        project=project,
    )

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(turn_request)]

    created = next(d for n, d in events if n == "plot")
    assert created["kind"] == "capacity_mix"
    assert created["network_id"] == network_id
    assert created["directive"] == directive


@respx.mock
async def test_create_figure_emits_custom_figure_event(tmp_path: Path) -> None:
    respx.get("http://app:8000/api/v1/agent/workdir/live-run").mock(
        return_value=httpx.Response(
            200,
            json={"run_id": None, "status": None, "name": None, "cancellable": False},
        )
    )
    project_id = "dead0000-0000-0000-0000-000000000000"
    project_dir = tmp_path / "projects" / project_id
    project_dir.mkdir(parents=True)
    figure_id = "deadbeef" * 4
    script = (
        "import json, sys\n"
        "json.dump({'version': 1, 'option': {}}, open(sys.argv[1], 'w'))\n"
    )

    respx.post("http://app:8000/api/v1/agent/project-figures").mock(
        return_value=httpx.Response(
            201,
            json={
                "figure_id": figure_id,
                "project_id": project_id,
                "title": "Capacity mix",
                "directive": f'::figure{{id="{figure_id}"}}',
            },
        )
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"script": script, "title": "Capacity mix"})
            yield {0: DeltaToolCall(name="create_figure", json_args=args)}
        else:
            yield "Here is the chart."

    request = TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="chart the capacity mix",
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        exec=ExecConfig(
            python="python3",
            timeout=30,
            output_cap=4096,
            default_repo_url="http://repo",
            dryrun_timeout=300,
            report_run_timeout=600,
        ),
        project=ProjectDirInfo(
            project_id=project_id, workflow_url="http://repo", workdir=str(project_dir)
        ),
    )

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(request)]

    created = next(d for n, d in events if n == "custom-figure")
    assert created["figure_id"] == figure_id
    assert created["title"] == "Capacity mix"
    assert created["directive"] == f'::figure{{id="{figure_id}"}}'


async def test_provider_error_becomes_error_event() -> None:
    async def stream_boom(messages, info: AgentInfo):
        msg = "rate limited"
        raise RuntimeError(msg)
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    with agent.override(model=FunctionModel(stream_function=stream_boom)):
        events = [e async for e in turn_events(_request())]
    assert events[-1][0] == "done"
    assert any(n == "error" for n, _ in events)


async def test_provider_http_error_event_carries_its_status() -> None:
    async def stream_refused(messages, info: AgentInfo):
        raise ModelHTTPError(
            status_code=401, model_name="llama3", body={"error": "bad key"}
        )
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    with agent.override(model=FunctionModel(stream_function=stream_refused)):
        events = [e async for e in turn_events(_request())]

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
        events = [e async for e in turn_events(_request())]

    error = next(d for n, d in events if n == "error")
    assert error["message"] == "model not allowed"


async def test_non_http_provider_failure_event_has_null_status() -> None:
    async def stream_boom(messages, info: AgentInfo):
        msg = "connection reset"
        raise RuntimeError(msg)
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    with agent.override(model=FunctionModel(stream_function=stream_boom)):
        events = [e async for e in turn_events(_request())]

    error = next(d for n, d in events if n == "error")
    assert error["kind"] == "provider"
    assert error["status"] is None


async def test_unreachable_endpoint_becomes_error_event() -> None:
    request = TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="hi",
        # Port 9 is unassigned locally, so the connection fails fast.
        roles={"chat": ModelConfig(model="llama3", base_url="http://127.0.0.1:9/v1")},
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
    )
    events = [e async for e in turn_events(request)]
    assert events[-1][0] == "done"
    assert any(n == "error" for n, _ in events)


@respx.mock
async def test_run_config_monitor_halts_and_hides_every_tool() -> None:
    """A run_config dispatch that comes back with a monitor_id halts, the
    model's next request carries no tools at all and the halt notice, so it
    gets exactly one more request to report and end the turn."""
    run_id = "8a3a2e6e-0000-0000-0000-000000000000"
    respx.post("http://app:8000/api/v1/agent/runs").mock(
        return_value=httpx.Response(
            201,
            json={
                "run_id": run_id,
                "status": "queued",
                "name": "config.yaml",
                "monitor_id": "mon-9",
            },
        )
    )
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
        events = [e async for e in turn_events(_exec_request())]

    assert len(received_info) == 2
    assert len(received_info[0].function_tools) > 0
    assert received_info[1].function_tools == []
    instructions = received_messages[1][-1].instructions or ""
    assert (
        "Tools are off for the rest of this turn: monitor mon-9 armed on run "
        "config.yaml. Tell the user what is running and end your reply."
    ) in instructions
    names = [n for n, _ in events]
    assert names.count("tool-call") == 1
    assert "done" in names


@respx.mock
async def test_tool_call_budget_exhausted_yields_budget_error() -> None:
    """A model that keeps calling a tool forever hits the per-turn budget
    instead of looping past it, and the stream reports why."""
    respx.get("http://app:8000/api/v1/agent/networks").mock(
        return_value=httpx.Response(200, json=[{"id": "n1", "name": "scenario-a"}])
    )

    async def stream_model(messages, info: AgentInfo):
        yield {0: DeltaToolCall(name="list_networks", json_args="{}")}

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_request())]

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


@respx.mock
async def test_tree_request_budget_exhausted_yields_budget_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model that keeps requesting past the tree budget ends the turn with a
    `budget` error naming the request budget, after usage."""
    monkeypatch.setattr("agent.deps.TREE_REQUEST_BUDGET", 3)
    respx.get("http://app:8000/api/v1/agent/networks").mock(
        return_value=httpx.Response(200, json=[{"id": "n1", "name": "scenario-a"}])
    )

    async def stream_model(messages, info: AgentInfo):
        yield {0: DeltaToolCall(name="list_networks", json_args="{}")}

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_request())]

    names = [n for n, _ in events]
    assert names.index("usage") < names.index("error")
    error = next(d for n, d in events if n == "error")
    assert error["kind"] == "budget"
    assert "Request budget of 3" in error["message"]
    assert names.count("done") == 1
    assert names[-1] == "done"
