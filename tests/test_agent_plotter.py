"""The plotter: a nested agent renders exactly one figure per dispatch.

`plotter_agent.override(model=FunctionModel(...))` scripts the nested tool
calls (list_cards, render_card) against a respx-stubbed figures
back-channel, `run_plotter` wires it to the outer turn's model and usage.
"""

import asyncio
import json

import httpx
import pytest
import respx
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RunUsage

from agent import plot_tools
from agent.deps import TurnDeps
from agent.plotter import (
    PlotFailure,
    PlotOutcome,
    list_cards_impl,
    plotter_agent,
    run_plotter,
)
from agent.schemas import ProjectDirInfo
from tests.helpers.agent import tool_names

CARDS_URL = "http://app:8000/api/v1/agent/figures/cards"
RENDER_URL = "http://app:8000/api/v1/agent/figures/render"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
def project() -> ProjectDirInfo:
    return ProjectDirInfo(
        project_id=PROJECT_ID,
        workflow_url="http://repo",
        workdir=f"/nonexistent/projects/{PROJECT_ID}",
        stage="pre-bundle",
    )


@pytest.fixture
async def deps(project: ProjectDirInfo):
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            project=project,
        )


def _rendered_figure(**overrides: object) -> dict:
    base = {
        "figure_id": "1-assumptions/figure.png",
        "interactive_id": "1-assumptions/figure.html",
        "name": "assumptions",
        "caption": "House assumptions for the baseline.",
        "media_type": "image/png",
        "plot_id": "assumptions",
        "params": {},
        "numbers": {"count": 3},
        "source": {"kind": "baseline"},
    }
    base.update(overrides)
    return base


def _last_part(messages, tool_name: str, part_type: type):
    for message in reversed(messages):
        for part in getattr(message, "parts", []):
            if isinstance(part, part_type) and part.tool_name == tool_name:
                return part
    return None


def _final_call(info: AgentInfo, kind: str, data: dict) -> ModelResponse:
    """A tool call to the output tool for one member of the output union.

    pydantic-ai gives a union output type one output tool per member, named
    `final_result_<TypeName>`, taking that type's fields directly as args.
    """
    tool_name = next(t.name for t in info.output_tools if t.name.endswith(kind))
    return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=data)])


# --- nested agent: card first, then render -----------------------------------


@respx.mock
async def test_lists_cards_then_renders_returns_plot_outcome_with_route_figure_id(
    deps: TurnDeps,
) -> None:
    respx.get(CARDS_URL).mock(
        return_value=httpx.Response(
            200, json={"cards": ["assumptions"], "index": "# INDEX\nassumptions: ..."}
        )
    )
    respx.post(RENDER_URL).mock(
        return_value=httpx.Response(201, json=_rendered_figure())
    )
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name="list_cards", args={})])
        if calls["n"] == 2:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="render_card",
                        args={"plot_id": "assumptions", "params": {}, "slug": None},
                    )
                ]
            )
        rendered = _last_part(messages, "render_card", ToolReturnPart).content
        return _final_call(
            info,
            "PlotOutcome",
            {
                "card_used": rendered["plot_id"],
                "plot_id": rendered["plot_id"],
                "figure_id": rendered["figure_id"],
                "interactive_id": rendered["interactive_id"],
                "caption": rendered["caption"],
                "params": rendered["params"],
                "numbers": rendered["numbers"],
            },
        )

    with plotter_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_plotter(
            deps,
            request="show me the house assumptions",
            source={"kind": "baseline", "model": "pypsa-eur", "variant": "config.yaml"},
            reference="auto",
            nearest_card=None,
            usage=RunUsage(),
        )

    assert isinstance(outcome, PlotOutcome)
    assert outcome.figure_id == "1-assumptions/figure.png"
    assert outcome.plot_id == "assumptions"
    assert calls["n"] == 3


# --- render_card self-correction ----------------------------------------------


@respx.mock
async def test_render_card_422_is_retried_with_corrected_params_and_succeeds(
    deps: TurnDeps,
) -> None:
    respx.post(RENDER_URL).mock(
        side_effect=[
            httpx.Response(422, json={"detail": "legal params: {'layer': [...] }"}),
            httpx.Response(
                201, json=_rendered_figure(figure_id="2-assumptions/figure.png")
            ),
        ]
    )
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="render_card",
                        args={
                            "plot_id": "assumptions",
                            "params": {"bogus": 1},
                            "slug": None,
                        },
                    )
                ]
            )
        if calls["n"] == 2:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="render_card",
                        args={"plot_id": "assumptions", "params": {}, "slug": None},
                    )
                ]
            )
        rendered = _last_part(messages, "render_card", ToolReturnPart).content
        return _final_call(
            info,
            "PlotOutcome",
            {
                "card_used": rendered["plot_id"],
                "plot_id": rendered["plot_id"],
                "figure_id": rendered["figure_id"],
                "interactive_id": rendered["interactive_id"],
                "caption": rendered["caption"],
                "params": rendered["params"],
                "numbers": rendered["numbers"],
            },
        )

    with plotter_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_plotter(
            deps,
            request="show me the house assumptions",
            source={"kind": "baseline"},
            reference="auto",
            nearest_card=None,
            usage=RunUsage(),
        )

    assert isinstance(outcome, PlotOutcome)
    assert outcome.figure_id == "2-assumptions/figure.png"
    assert calls["n"] == 3


@respx.mock
async def test_render_card_retries_exhausted_yields_plot_failure(
    deps: TurnDeps,
) -> None:
    respx.post(RENDER_URL).mock(
        return_value=httpx.Response(
            422, json={"detail": "legal params: {'layer': [...]}"}
        )
    )

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="render_card",
                    args={
                        "plot_id": "assumptions",
                        "params": {"bogus": 1},
                        "slug": None,
                    },
                )
            ]
        )

    with plotter_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_plotter(
            deps,
            request="show me the house assumptions",
            source={"kind": "baseline"},
            reference="auto",
            nearest_card=None,
            usage=RunUsage(),
        )

    assert isinstance(outcome, PlotFailure)
    assert outcome.error


# --- nested usage adds to the outer RunUsage -----------------------------------


@respx.mock
async def test_nested_run_usage_adds_to_the_outer_run_usage(deps: TurnDeps) -> None:
    respx.post(RENDER_URL).mock(
        return_value=httpx.Response(201, json=_rendered_figure())
    )
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="render_card",
                        args={"plot_id": "assumptions", "params": {}, "slug": None},
                    )
                ]
            )
        rendered = _last_part(messages, "render_card", ToolReturnPart).content
        return _final_call(
            info,
            "PlotOutcome",
            {
                "card_used": rendered["plot_id"],
                "plot_id": rendered["plot_id"],
                "figure_id": rendered["figure_id"],
                "interactive_id": rendered["interactive_id"],
                "caption": rendered["caption"],
                "params": rendered["params"],
                "numbers": rendered["numbers"],
            },
        )

    usage = RunUsage()
    assert usage.requests == 0
    with plotter_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_plotter(
            deps,
            request="show me the house assumptions",
            source={"kind": "baseline"},
            reference="auto",
            nearest_card=None,
            usage=usage,
        )

    assert isinstance(outcome, PlotOutcome)
    assert usage.requests > 0


# --- list_cards degrades on failure instead of raising --------------------------


@respx.mock
async def test_list_cards_impl_returns_error_string_on_a_failed_response(
    deps: TurnDeps,
) -> None:
    """A transient cards-listing failure must not escape as an exception.

    run_plotter only catches UnexpectedModelBehavior, so a raised HTTPStatusError
    here would abort the whole outer turn instead of degrading to a PlotFailure.
    """
    respx.get(CARDS_URL).mock(
        return_value=httpx.Response(500, json={"detail": "cards index unreadable"})
    )

    result = await list_cards_impl(deps)

    assert "cards index unreadable" in result


@respx.mock
async def test_list_cards_impl_returns_error_string_on_a_transport_error(
    deps: TurnDeps,
) -> None:
    respx.get(CARDS_URL).mock(side_effect=httpx.ConnectError("boom"))

    result = await list_cards_impl(deps)

    assert "boom" in result


# --- plot_impl gating -----------------------------------------------------------


async def test_plot_impl_without_model_returns_error_dict(deps: TurnDeps) -> None:
    assert deps.model is None

    result = await plot_tools.plot_impl(
        deps,
        request="show me the house assumptions",
        source="baseline",
        network_path=None,
        model="pypsa-eur",
        variant="config.yaml",
        reference="auto",
        nearest_card=None,
        usage=RunUsage(),
    )

    assert "error" in result


async def test_plot_impl_network_source_without_path_returns_error_dict(
    deps: TurnDeps,
) -> None:
    """A network source needs a path, nothing downstream can fix a missing one.

    Set a dummy deps.model so the check under test is the one that fires: a
    real nested run here (wrong-typed model) would blow up loudly instead of
    quietly returning the wrong error, so this also guards against a
    regression that removes the early return.
    """
    deps.model = object()  # type: ignore[assignment]

    result = await plot_tools.plot_impl(
        deps,
        request="show me the fleet dispatch",
        source="network",
        network_path=None,
        model="pypsa-eur",
        variant="config.yaml",
        reference="auto",
        nearest_card=None,
        usage=RunUsage(),
    )

    assert "network_path" in result["error"]


@respx.mock
async def test_plot_impl_success_dict_carries_media_type_and_name(
    deps: TurnDeps,
) -> None:
    """PlotOutcome itself has no media_type or name, but the frontend's
    inline-image vs iframe branch keys off media_type, and the run/figure
    chip needs a name. plot_impl must fill both in on every successful call."""
    respx.post(RENDER_URL).mock(
        return_value=httpx.Response(201, json=_rendered_figure())
    )
    deps.model = object()  # type: ignore[assignment] # forced by the override below

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        for message in messages:
            for part in getattr(message, "parts", []):
                if isinstance(part, ToolReturnPart) and part.tool_name == "render_card":
                    rendered = part.content
                    return _final_call(
                        info,
                        "PlotOutcome",
                        {
                            "card_used": rendered["plot_id"],
                            "plot_id": rendered["plot_id"],
                            "figure_id": rendered["figure_id"],
                            "interactive_id": rendered["interactive_id"],
                            "caption": rendered["caption"],
                            "params": rendered["params"],
                            "numbers": rendered["numbers"],
                        },
                    )
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="render_card",
                    args={"plot_id": "assumptions", "params": {}, "slug": None},
                )
            ]
        )

    with plotter_agent.override(model=FunctionModel(model_fn)):
        result = await plot_tools.plot_impl(
            deps,
            request="show me the house assumptions",
            source="baseline",
            network_path=None,
            model="pypsa-eur",
            variant="config.yaml",
            reference="auto",
            nearest_card=None,
            usage=RunUsage(),
        )

    assert "error" not in result
    assert result["media_type"] == "image/png"
    assert result["name"]


@respx.mock
async def test_plot_impl_forwards_run_id_into_the_render_source(
    deps: TurnDeps,
) -> None:
    """plot_impl must fold a run id into the render request's source dict,
    so the phase 5 post-oracle can read it back from the card's meta.json."""
    deps.model = object()  # type: ignore[assignment] # forced by the override below
    render_route = respx.post(RENDER_URL).mock(
        return_value=httpx.Response(201, json=_rendered_figure())
    )

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        for message in messages:
            for part in getattr(message, "parts", []):
                if isinstance(part, ToolReturnPart) and part.tool_name == "render_card":
                    rendered = part.content
                    return _final_call(
                        info,
                        "PlotOutcome",
                        {
                            "card_used": rendered["plot_id"],
                            "plot_id": rendered["plot_id"],
                            "figure_id": rendered["figure_id"],
                            "interactive_id": rendered["interactive_id"],
                            "caption": rendered["caption"],
                            "params": rendered["params"],
                            "numbers": rendered["numbers"],
                        },
                    )
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="render_card",
                    args={"plot_id": "assumptions", "params": {}, "slug": None},
                )
            ]
        )

    with plotter_agent.override(model=FunctionModel(model_fn)):
        result = await plot_tools.plot_impl(
            deps,
            request="show me the fleet dispatch for this run",
            source="network",
            network_path="results/run/networks/net.nc",
            model="pypsa-eur",
            variant="config.yaml",
            reference="none",
            nearest_card=None,
            usage=RunUsage(),
            run_id="11111111-1111-1111-1111-111111111111",
        )

    assert "error" not in result
    sent = json.loads(render_route.calls.last.request.content)
    assert sent["source"] == {
        "kind": "network",
        "path": "results/run/networks/net.nc",
        "run_id": "11111111-1111-1111-1111-111111111111",
    }


@respx.mock
async def test_run_plotter_forwards_nested_events_with_parent_id(
    deps: TurnDeps,
) -> None:
    """Each plotter call reaches the outer queue tagged plotter, under the plot call."""
    respx.get(CARDS_URL).mock(
        return_value=httpx.Response(200, json={"cards": [], "index": "# INDEX"})
    )
    deps.events = asyncio.Queue()
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name="list_cards", args={})])
        return _final_call(info, "PlotFailure", {"error": "no card fits"})

    with plotter_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_plotter(
            deps,
            request="something no card draws",
            source={"kind": "baseline"},
            reference="auto",
            nearest_card=None,
            usage=RunUsage(),
            parent_id="plot-1",
        )

    assert isinstance(outcome, PlotFailure)
    events = []
    while not deps.events.empty():
        events.append(deps.events.get_nowait())
    assert [(n, d["name"], d["agent"], d["parent_id"]) for n, d in events] == [
        ("tool-call", "list_cards", "plotter", "plot-1"),
        ("tool-result", "list_cards", "plotter", "plot-1"),
    ]


# --- visibility gate -------------------------------------------------------------


async def test_plot_tool_exposed_with_a_project(deps: TurnDeps) -> None:
    assert "plot" in await tool_names(deps)


async def test_plot_tool_hidden_without_a_project(deps: TurnDeps) -> None:
    deps.project = None

    names = await tool_names(deps)

    assert "plot" not in names


async def test_plot_tool_hidden_at_scoping(deps: TurnDeps) -> None:
    assert deps.project is not None
    deps.project.stage = "scoping"

    assert "plot" not in await tool_names(deps)
