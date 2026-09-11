"""The loop translates a PydanticAI run into the SSE event protocol."""

import json
from pathlib import Path

import httpx
import respx
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.test import TestModel

from agent.interview import STUDY_CORE, STUDY_STAGES
from agent.loop import turn_events, turn_sse
from agent.plotter import plotter_agent
from agent.schemas import (
    AppConfig,
    ExecConfig,
    ModelConfig,
    ProjectDirInfo,
    RecordedEntry,
    Stage,
    TextEntry,
    TurnRequest,
)
from agent.tools import agent


def _request(
    prompt: str = "list my networks",
    history: list | None = None,
    instructions: str | None = None,
) -> TurnRequest:
    return TurnRequest(
        session_id="s1",
        message_id="m1",
        prompt=prompt,
        history=history or [],
        instructions=instructions,
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
    )


def _exec_request(
    project: ProjectDirInfo | None = None, stage: Stage = "post-oracle"
) -> TurnRequest:
    """A turn with exec and a project; post-oracle, where the exec tools show."""
    return TurnRequest(
        session_id="s1",
        message_id="m1",
        prompt="run the workflow",
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        exec=ExecConfig(
            python="python3",
            timeout=30,
            output_cap=4096,
            default_repo_url="http://repo",
        ),
        project=project
        or ProjectDirInfo(
            project_id="dead0000-0000-0000-0000-000000000000",
            workflow_url="http://repo",
            workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
            stage=stage,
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


async def test_turn_sse_frames_the_same_events() -> None:
    with agent.override(model=TestModel(custom_output_text="hello")):
        framed = [e async for e in turn_sse(_request())]
        plain = [e async for e in turn_events(_request())]
    assert all(chunk.endswith("\n\n") for chunk in framed)
    assert _parse(framed) == plain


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
async def test_the_research_dispatches_reach_the_model_request() -> None:
    """The consultant is told to scope through the scoper, never from memory."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_request())]

    assert received
    instructions = received[0][-1].instructions
    assert "scope_question" in instructions
    assert "research_policy" in instructions
    assert "never from memory" in instructions


@respx.mock
async def test_consultant_instructions_reach_every_request() -> None:
    """CONSULTANT is always on, with or without a project."""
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


@respx.mock
async def test_study_instructions_reach_the_model_request_at_the_projects_stage() -> (
    None
):
    """A scoping turn reads the core and the scoping block, not the later ones."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_exec_request(stage="scoping"))]

    assert received
    instructions = received[0][-1].instructions
    assert STUDY_CORE.strip() in instructions
    assert STUDY_STAGES["scoping"].strip() in instructions
    assert STUDY_STAGES["pre-bundle"].strip() not in instructions
    assert "submit_bundle" not in instructions


@respx.mock
async def test_a_pre_bundle_turn_reads_the_pre_bundle_block() -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_exec_request(stage="pre-bundle"))]

    instructions = received[0][-1].instructions
    assert STUDY_STAGES["pre-bundle"].strip() in instructions
    assert STUDY_STAGES["scoping"].strip() not in instructions
    assert "submit_bundle" in instructions


@respx.mock
async def test_study_instructions_absent_without_a_project() -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_request())]

    assert received
    instructions = received[0][-1].instructions
    assert "check_artifacts" not in instructions
    assert "submit_bundle" not in instructions


@respx.mock
async def test_usage_carries_cache_token_counts() -> None:
    with agent.override(
        model=TestModel(call_tools=[], custom_output_text="Hello there")
    ):
        events = [e async for e in turn_events(_request())]

    usage = next(d for n, d in events if n == "usage")
    assert usage["cache_read_tokens"] == 0
    assert usage["cache_write_tokens"] == 0


@respx.mock
async def test_save_report_emits_report_created() -> None:
    respx.post("http://app:8000/api/v1/agent/reports").mock(
        return_value=httpx.Response(
            201,
            json={"report_id": "8a3a2e6e-0000-0000-0000-000000000000", "name": "R"},
        )
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"name": "R", "markdown": "## A\nx"})
            yield {0: DeltaToolCall(name="save_report", json_args=args)}
        else:
            yield "Saved."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_request())]

    created = next(d for n, d in events if n == "report-created")
    assert created["name"] == "R"


@respx.mock
async def test_ensure_baseline_emits_run_created() -> None:
    run_id = "8a3a2e6e-0000-0000-0000-000000000000"
    respx.post("http://app:8000/api/v1/agent/baseline").mock(
        return_value=httpx.Response(
            201,
            json={
                "run_id": run_id,
                "name": "config.yaml",
                "status": "queued",
                "variant": "config.yaml",
                "solved_path": "results/networks/base.nc",
                "ready": False,
                "created": True,
            },
        )
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"model": "pypsa-eur", "variant": "config.yaml"})
            yield {0: DeltaToolCall(name="ensure_baseline", json_args=args)}
        else:
            yield "Baseline is running."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_exec_request())]

    created = next(d for n, d in events if n == "run-created")
    assert created["run_id"] == run_id
    assert created["name"]


@respx.mock
async def test_ensure_baseline_reuse_emits_no_run_created() -> None:
    """A reused baseline (created=False) must not surface a duplicate chip."""
    run_id = "8a3a2e6e-0000-0000-0000-000000000000"
    respx.post("http://app:8000/api/v1/agent/baseline").mock(
        return_value=httpx.Response(
            201,
            json={
                "run_id": run_id,
                "name": "config.yaml",
                "status": "completed",
                "variant": "config.yaml",
                "solved_path": "results/networks/base.nc",
                "ready": True,
                "created": False,
            },
        )
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"model": "pypsa-eur", "variant": "config.yaml"})
            yield {0: DeltaToolCall(name="ensure_baseline", json_args=args)}
        else:
            yield "The baseline is ready."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_exec_request())]

    names = [n for n, _ in events]
    assert "tool-result" in names
    assert "run-created" not in names


@respx.mock
async def test_submit_bundle_emits_run_created() -> None:
    run_id = "8a3a2e6e-0000-0000-0000-000000000000"
    respx.post("http://app:8000/api/v1/agent/bundle/submit").mock(
        return_value=httpx.Response(
            201,
            json={
                "run_id": run_id,
                "name": "bundle-run-1",
                "status": "queued",
                "model": "pypsa-eur",
                "variant": "config.yaml",
                "configfile": ".pypsa-app/sessions/s1/runs/1/config.yaml",
                "targets": ["results/networks/base_s.nc"],
                "manifest_path": ".pypsa-app/sessions/s1/runs/1/manifest.json",
            },
        )
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="submit_bundle", json_args="{}")}
        else:
            yield "Bundle dispatched."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_exec_request())]

    created = next(d for n, d in events if n == "run-created")
    assert created["run_id"] == run_id
    assert created["name"] == "bundle-run-1"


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
        prompt="attach the chart",
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        exec=ExecConfig(
            python="python3",
            timeout=30,
            output_cap=4096,
            default_repo_url="http://repo",
        ),
        project=ProjectDirInfo(
            project_id=project_id,
            workflow_url="http://repo",
            workdir=str(project_dir),
            stage="post-oracle",
        ),
    )

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(request)]

    created = next(d for n, d in events if n == "figure")
    assert created["figure_id"] == "aaaa1111.png"
    assert created["name"] == "Chart"
    assert created["media_type"] == "image/png"


async def test_plot_result_with_figure_id_emits_figure_event() -> None:
    """A plot tool result carrying figure_id must emit `figure` with interactive_id."""

    def plotter_model_fn(messages: list, info: AgentInfo) -> ModelResponse:
        tool_name = next(
            t.name for t in info.output_tools if t.name.endswith("PlotOutcome")
        )
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name=tool_name,
                    args={
                        "card_used": "assumptions",
                        "plot_id": "assumptions",
                        "figure_id": "1-assumptions/figure.png",
                        "interactive_id": "1-assumptions/figure.html",
                        "caption": "House assumptions for the baseline.",
                        "params": {},
                        "numbers": {},
                    },
                )
            ]
        )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"request": "show the house assumptions"})
            yield {0: DeltaToolCall(name="plot", json_args=args)}
        else:
            yield "Here is the figure."

    request = TurnRequest(
        session_id="s1",
        message_id="m1",
        prompt="plot the house assumptions",
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        project=ProjectDirInfo(
            project_id="dead0000-0000-0000-0000-000000000000",
            workflow_url="http://repo",
            workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
            stage="post-oracle",
        ),
    )

    with (
        plotter_agent.override(model=FunctionModel(plotter_model_fn)),
        agent.override(model=FunctionModel(stream_function=stream_model)),
    ):
        events = [e async for e in turn_events(request)]

    created = next(d for n, d in events if n == "figure")
    assert created["figure_id"] == "1-assumptions/figure.png"
    assert created["interactive_id"] == "1-assumptions/figure.html"
    # PlotOutcome itself carries neither field. The frontend's inline-image
    # vs iframe branch keys off media_type, so a plot-rendered figure must
    # carry a real one plus a non-empty name for the chip's label.
    assert created["media_type"] == "image/png"
    assert created["name"]


@respx.mock
async def test_nested_plotter_calls_stream_tagged_before_the_outer_result() -> None:
    """The plotter's own list_cards call reaches the stream, parented on plot,
    after plot's tool-call and before plot's tool-result; one figure chip."""
    respx.get("http://app:8000/api/v1/agent/figures/cards").mock(
        return_value=httpx.Response(200, json={"cards": [], "index": "# INDEX"})
    )
    nested_calls = {"n": 0}

    def plotter_model_fn(messages: list, info: AgentInfo) -> ModelResponse:
        nested_calls["n"] += 1
        if nested_calls["n"] == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name="list_cards", args={})])
        tool_name = next(
            t.name for t in info.output_tools if t.name.endswith("PlotOutcome")
        )
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name=tool_name,
                    args={
                        "card_used": "assumptions",
                        "plot_id": "assumptions",
                        "figure_id": "1-assumptions/figure.png",
                        "interactive_id": "1-assumptions/figure.html",
                        "caption": "House assumptions for the baseline.",
                        "params": {},
                        "numbers": {},
                    },
                )
            ]
        )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"request": "show the house assumptions"})
            yield {0: DeltaToolCall(name="plot", json_args=args)}
        else:
            yield "Here is the figure."

    request = TurnRequest(
        session_id="s1",
        message_id="m1",
        prompt="plot the house assumptions",
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        project=ProjectDirInfo(
            project_id="dead0000-0000-0000-0000-000000000000",
            workflow_url="http://repo",
            workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
            stage="post-oracle",
        ),
    )

    with (
        plotter_agent.override(model=FunctionModel(plotter_model_fn)),
        agent.override(model=FunctionModel(stream_function=stream_model)),
    ):
        events = [e async for e in turn_events(request)]

    calls = [(n, d) for n, d in events if n in {"tool-call", "tool-result"}]
    assert [(n, d["name"], d.get("agent")) for n, d in calls] == [
        ("tool-call", "plot", None),
        ("tool-call", "list_cards", "plotter"),
        ("tool-result", "list_cards", "plotter"),
        ("tool-result", "plot", None),
    ]
    plot_id = calls[0][1]["id"]
    assert calls[1][1]["parent_id"] == plot_id
    assert calls[2][1]["parent_id"] == plot_id
    assert [n for n, _ in events].count("figure") == 1


async def test_provider_error_becomes_error_event() -> None:
    async def stream_boom(messages, info: AgentInfo):
        msg = "rate limited"
        raise RuntimeError(msg)
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    with agent.override(model=FunctionModel(stream_function=stream_boom)):
        events = [e async for e in turn_events(_request())]
    assert events[-1][0] == "done"
    assert any(n == "error" for n, _ in events)


async def test_unreachable_endpoint_becomes_error_event() -> None:
    request = TurnRequest(
        session_id="s1",
        message_id="m1",
        prompt="hi",
        # Port 9 is unassigned locally, so the connection fails fast.
        model=ModelConfig(model="llama3", base_url="http://127.0.0.1:9/v1"),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
    )
    events = [e async for e in turn_events(request)]
    assert events[-1][0] == "done"
    assert any(n == "error" for n, _ in events)
