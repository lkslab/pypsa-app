"""The report writer: reads networks, specs and figures, writes report.md on request.

The writer's model is scripted; the artifact and figure back-channels are
stubbed by respx. The consultant's `compile_report` tool is exercised through
the outer agent with the writer overridden.
"""

import asyncio
import json

import httpx
import pytest
import respx
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage

from agent import tools
from agent.deps import TurnDeps
from agent.inventory import subagent_tools
from agent.nested_agents import SUBAGENTS
from agent.report_writer import (
    REPORT_WRITER_INSTRUCTIONS,
    ReportBrief,
    ReportFailure,
    list_figures_impl,
    list_project_networks_impl,
    report_agent,
    run_report_writer,
)
from agent.schemas import ProjectDirInfo, Stage
from pypsa_app.backend.referee.report import check_report as check_report_text
from pypsa_app.backend.referee.report import report_scaffold

PROJECT_ID = "11111111-1111-1111-1111-111111111111"
BASE = "http://app:8000/api/v1/agent"
FIGURE_ID = "0123456789abcdef0123456789abcdef"
FIGURES = [
    {
        "figure_id": FIGURE_ID,
        "project_id": PROJECT_ID,
        "title": "Optimised capacity by carrier",
        "directive": f'::figure{{id="{FIGURE_ID}"}}',
        "caption": "Optimised capacity by carrier, reference against tight cap.",
        "anchor": "fig-result",
        "kind": "grouped_bars",
    }
]
NETWORK_ID = "22222222-2222-2222-2222-222222222222"
NETWORKS = [
    {
        "id": NETWORK_ID,
        "name": "gb-2035.nc",
        "solved": True,
        "source_run_id": None,
        "snapshots": {
            "count": 8760,
            "start": "2013-01-01T00:00:00",
            "end": "2013-12-31T23:00:00",
            "frequency": "h",
        },
        "bus_carriers": ["AC", "H2"],
        "countries": ["GB"],
        "created_at": "2026-09-24T12:00:00Z",
        "record_missing": False,
        "record_path": None,
    }
]
PASS_VERDICT = {
    "checker": "report",
    "findings": [{"level": "pass", "code": "title", "msg": "ok"}],
}
FAIL_VERDICT = {
    "checker": "report",
    "findings": [
        {
            "level": "fail",
            "code": "title",
            "msg": "title is still the scaffold placeholder",
        }
    ],
}


@pytest.fixture
async def deps():
    async with httpx.AsyncClient() as http:
        deps = TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            project=ProjectDirInfo(
                project_id=PROJECT_ID,
                workdir=f"/nonexistent/projects/{PROJECT_ID}",
                stage="scoping",
            ),
            events=asyncio.Queue(),
        )
        # The dispatch guards on a configured model; the overrides below mean
        # it is never called.
        deps.model = object()  # type: ignore[assignment]
        yield deps


def _last_part(messages, tool_name: str, part_type: type):
    for message in reversed(messages):
        for part in getattr(message, "parts", []):
            if isinstance(part, part_type) and part.tool_name == tool_name:
                return part
    return None


def _final(info: AgentInfo, kind: str, data: dict) -> ModelResponse:
    tool_name = next(t.name for t in info.output_tools if t.name.endswith(kind))
    return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=data)])


def _call(tool: str, **args: object) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(tool_name=tool, args=args)])


def _drain(deps: TurnDeps) -> list[tuple[str, dict]]:
    assert deps.events is not None
    events = []
    while not deps.events.empty():
        events.append(deps.events.get_nowait())
    return events


def _stub_backchannel() -> dict[str, respx.Route]:
    return {
        "specs": respx.get(f"{BASE}/artifacts/specs.yaml").mock(
            return_value=httpx.Response(
                200, json={"name": "specs.yaml", "content": "question:\n  value: q\n"}
            )
        ),
        "report": respx.get(f"{BASE}/artifacts/report.md").mock(
            return_value=httpx.Response(
                200,
                json={"name": "report.md", "content": "# <what the study is about>\n"},
            )
        ),
        "networks": respx.get(f"{BASE}/networks").mock(
            return_value=httpx.Response(200, json=NETWORKS)
        ),
        "figures": respx.get(f"{BASE}/project-figures").mock(
            return_value=httpx.Response(200, json=FIGURES)
        ),
        "write": respx.put(f"{BASE}/artifacts/report.md").mock(
            return_value=httpx.Response(
                200, json={"name": "report.md", "verdict": FAIL_VERDICT}
            )
        ),
        "edit": respx.post(f"{BASE}/artifacts/report.md/edit").mock(
            return_value=httpx.Response(
                200, json={"name": "report.md", "verdict": PASS_VERDICT}
            )
        ),
    }


@respx.mock
async def test_reads_the_session_writes_the_report_and_works_down_the_verdict(
    deps: TurnDeps,
) -> None:
    routes = _stub_backchannel()
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            assert "Brief from the consultant" in str(messages[0].parts[-1].content)
            return _call("read_artifact", name="specs.yaml")
        if calls["n"] == 2:
            return _call("read_artifact", name="report.md")
        if calls["n"] == 3:
            return _call("list_networks")
        if calls["n"] == 4:
            seen["networks"] = _last_part(
                messages, "list_networks", ToolReturnPart
            ).content
            return _call("list_figures")
        if calls["n"] == 5:
            seen["figures"] = _last_part(
                messages, "list_figures", ToolReturnPart
            ).content
            return _call(
                "write_report",
                content="# <what the study is about>\n## Problem Statement\n- q\n",
            )
        if calls["n"] == 6:
            seen["write"] = _last_part(messages, "write_report", ToolReturnPart).content
            return _call(
                "edit_report",
                old_string="# <what the study is about>",
                new_string="# Coal exit cost for DE",
            )
        seen["edit"] = _last_part(messages, "edit_report", ToolReturnPart).content
        return _final(
            info,
            "ReportBrief",
            {
                "sections_written": ["Problem Statement"],
                "figures_embedded": [FIGURE_ID],
                "gaps": ["Policy Context: no policy fact settled yet"],
                "open_findings": [],
                "plain_summary": "The report holds the problem statement so far.",
            },
        )

    with report_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_report_writer(
            deps,
            brief="The user wants a first draft; the question is the coal exit.",
            usage=RunUsage(),
            parent_id="compile-1",
        )

    assert isinstance(outcome, ReportBrief)
    assert outcome.sections_written == ["Problem Statement"]
    assert seen["networks"] == NETWORKS
    assert seen["figures"] == FIGURES
    assert seen["write"]["verdict"] == FAIL_VERDICT
    assert seen["edit"]["verdict"] == PASS_VERDICT
    assert json.loads(routes["write"].calls[0].request.content)["content"].startswith(
        "# "
    )
    assert json.loads(routes["edit"].calls[0].request.content) == {
        "old_string": "# <what the study is about>",
        "new_string": "# Coal exit cost for DE",
    }
    writer = [
        d for n, d in _drain(deps) if n == "tool-call" and d["agent"] == "report_writer"
    ]
    assert [d["name"] for d in writer] == [
        "read_artifact",
        "read_artifact",
        "list_networks",
        "list_figures",
        "write_report",
        "edit_report",
    ]
    assert all(d["parent_id"] == "compile-1" for d in writer)


@respx.mock
async def test_a_writer_that_gives_up_returns_the_failure(deps: TurnDeps) -> None:
    _stub_backchannel()

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        return _final(info, "ReportFailure", {"error": "nothing is settled yet"})

    with report_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_report_writer(deps, brief="draft", usage=RunUsage())

    assert outcome == ReportFailure(error="nothing is settled yet")


@respx.mock
async def test_list_figures_surfaces_a_back_channel_error(deps: TurnDeps) -> None:
    respx.get(f"{BASE}/project-figures").mock(
        return_value=httpx.Response(409, json={"detail": "Session has no project"})
    )

    assert await list_figures_impl(deps) == {"error": "Session has no project"}


@respx.mock
async def test_list_figures_surfaces_a_transport_error(deps: TurnDeps) -> None:
    respx.get(f"{BASE}/project-figures").mock(side_effect=httpx.ConnectError("boom"))

    result = await list_figures_impl(deps)

    assert isinstance(result, dict)
    assert "error" in result


@respx.mock
async def test_list_networks_surfaces_a_back_channel_error(deps: TurnDeps) -> None:
    respx.get(f"{BASE}/networks").mock(
        return_value=httpx.Response(409, json={"detail": "Session has no project"})
    )

    result = await list_project_networks_impl(deps)

    assert isinstance(result, dict)
    assert "409" in result["error"]


@respx.mock
async def test_list_networks_surfaces_a_transport_error(deps: TurnDeps) -> None:
    respx.get(f"{BASE}/networks").mock(side_effect=httpx.ConnectError("boom"))

    result = await list_project_networks_impl(deps)

    assert isinstance(result, dict)
    assert "error" in result


@respx.mock
async def test_a_session_without_a_study_reports_from_the_networks(
    deps: TurnDeps,
) -> None:
    """The user brought a solved network and had a chart drawn: an empty
    specs (`keys: {}`) must not stop the report. The writer takes the
    Modelling Ansatz off the network summary, opts out of policy in one
    bullet and writes Results; the referee passes fill-order on it."""
    routes = _stub_backchannel()
    routes["specs"].mock(
        return_value=httpx.Response(
            200,
            json={
                "name": "specs.yaml",
                "content": 'schema_version: "1"\nkeys: {}\n',
            },
        )
    )
    routes["report"].mock(
        return_value=httpx.Response(
            200, json={"name": "report.md", "content": report_scaffold()}
        )
    )
    written: list[str] = []

    def write_side_effect(request: httpx.Request) -> httpx.Response:
        content = json.loads(request.content)["content"]
        written.append(content)
        verdict = check_report_text(content, "scoping")
        return httpx.Response(
            200,
            json={"name": "report.md", "verdict": verdict.model_dump(mode="json")},
        )

    routes["write"].mock(side_effect=write_side_effect)
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("read_artifact", name="specs.yaml")
        if calls["n"] == 2:
            return _call("read_artifact", name="report.md")
        if calls["n"] == 3:
            return _call("list_networks")
        if calls["n"] == 4:
            return _call("list_figures")
        if calls["n"] == 5:
            network = _last_part(messages, "list_networks", ToolReturnPart).content[0]
            figure = _last_part(messages, "list_figures", ToolReturnPart).content[0]
            text = report_scaffold(title="The user's GB 2035 network")
            text = text.replace(
                "<!-- z:problem-statement -->\n",
                "<!-- z:problem-statement -->\n"
                "- The user asks what their GB network builds.\n"
                "- The decision is whether the fleet is credible.\n"
                "- A capacity picture with its cost counts as an answer.\n",
            )
            text = text.replace(
                "<!-- z:modelling-ansatz -->\n",
                "<!-- z:modelling-ansatz -->\n"
                f"- The user brought {network['name']}, solved.\n"
                f"- It covers {', '.join(network['countries'])}.\n"
                f"- {network['snapshots']['count']} hourly snapshots.\n"
                f"- Bus carriers: {', '.join(network['bus_carriers'])}.\n",
            )
            text = text.replace(
                "<!-- z:policy-context -->\n",
                "<!-- z:policy-context -->\n"
                "- No policy target or rule frames this session.\n",
            )
            text = text.replace(
                "<!-- z:fig-result -->\n",
                f"<!-- z:fig-result -->\n{figure['directive']}\n",
            )
            text = text.replace(
                "<!-- z:results-policy-read -->\n",
                "<!-- z:results-policy-read -->\n"
                "- Nothing policy-related was settled in this session.\n",
            )
            return _call("write_report", content=text)
        verdict = _last_part(messages, "write_report", ToolReturnPart).content[
            "verdict"
        ]
        return _final(
            info,
            "ReportBrief",
            {
                "sections_written": [
                    "Problem Statement",
                    "Modelling Ansatz",
                    "Policy Context",
                    "Results",
                ],
                "figures_embedded": [FIGURE_ID],
                "gaps": [],
                "open_findings": [
                    f["code"] for f in verdict["findings"] if f["level"] == "fail"
                ],
                "plain_summary": "Written from the network and the chart.",
            },
        )

    with report_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_report_writer(
            deps, brief="Put the chart into a report.", usage=RunUsage()
        )

    assert isinstance(outcome, ReportBrief)
    assert outcome.open_findings == []
    assert "Results" in outcome.sections_written
    assert f'::figure{{id="{FIGURE_ID}"}}' in written[0]
    assert "gb-2035.nc" in written[0]


# --- the consultant's dispatch -----------------------------------------------


async def _tool_names(deps: TurnDeps) -> set[str]:
    model = TestModel(call_tools=[], custom_output_text="ok")
    await tools.agent.run("hi", deps=deps, model=model)
    return {t.name for t in model.last_model_request_parameters.function_tools}


@pytest.mark.parametrize("stage", ["scoping", "pre-bundle", "post-oracle"])
async def test_compile_report_shows_at_every_stage_with_a_project(
    deps: TurnDeps, stage: Stage
) -> None:
    assert deps.project is not None
    deps.project.stage = stage

    assert "compile_report" in await _tool_names(deps)


async def test_compile_report_hidden_without_a_project(deps: TurnDeps) -> None:
    deps.project = None

    assert "compile_report" not in await _tool_names(deps)


async def test_compile_report_returns_the_brief_as_a_dict(deps: TurnDeps) -> None:
    briefs: list[str] = []

    def writer_fn(messages, info: AgentInfo) -> ModelResponse:
        briefs.append(str(messages[0].parts[-1].content))
        return _final(
            info,
            "ReportBrief",
            {"sections_written": ["Problem Statement"], "plain_summary": "Drafted."},
        )

    def consultant_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call("compile_report", brief="The user wants the draft now.")
        result = _last_part(messages, "compile_report", ToolReturnPart).content
        return ModelResponse(parts=[TextPart(content=json.dumps(result))])

    with (
        report_agent.override(model=FunctionModel(writer_fn)),
        tools.agent.override(model=FunctionModel(consultant_fn)),
    ):
        run = await tools.agent.run("write the report", deps=deps)

    assert json.loads(run.output) == {
        "sections_written": ["Problem Statement"],
        "figures_embedded": [],
        "gaps": [],
        "open_findings": [],
        "plain_summary": "Drafted.",
    }
    assert "The user wants the draft now." in briefs[0]


async def test_compile_report_refuses_without_a_model(deps: TurnDeps) -> None:
    deps.model = None

    def consultant_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call("compile_report", brief="draft")
        result = _last_part(messages, "compile_report", ToolReturnPart).content
        return ModelResponse(parts=[TextPart(content=json.dumps(result))])

    with tools.agent.override(model=FunctionModel(consultant_fn)):
        run = await tools.agent.run("write the report", deps=deps)

    assert json.loads(run.output) == {"error": "No model is configured for this turn."}


def test_the_writer_is_registered_for_the_context_tab() -> None:
    spec = SUBAGENTS["report_writer"]

    assert spec.agent is report_agent
    assert spec.source == "src/agent/report_writer.py"
    assert "Problem Statement" in spec.instructions
    assert "fig-dispatch-weeks" in spec.instructions


def test_the_instructions_do_not_gate_the_report_on_the_specs() -> None:
    assert "runs key" not in REPORT_WRITER_INSTRUCTIONS
    assert "keys: {}" in REPORT_WRITER_INSTRUCTIONS
    assert "list_networks" in REPORT_WRITER_INSTRUCTIONS


async def test_the_context_tab_lists_the_networks_tool(deps: TurnDeps) -> None:
    names = {t.name for t in await subagent_tools(SUBAGENTS["report_writer"], deps)}

    assert {"list_networks", "list_figures", "read_artifact"} <= names
