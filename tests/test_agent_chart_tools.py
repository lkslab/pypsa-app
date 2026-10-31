"""Chart tools: list_chart_sources and create_chart over the app's chart services."""

import pytest

from pypsa_app.backend.agent import charts_tools, effects
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.events import ref_part
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.agent import ChartPart
from pypsa_app.backend.schemas.charts import (
    ChartDefinition,
    ChartLint,
    ChartRenderRequest,
    ChartRenderResponse,
)
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.charts.presets import PRESETS
from pypsa_app.backend.services.charts.registry import source_infos
from tests.helpers.agent import (
    bare_deps,
    deps_for,
    instructions_text,
    local_exec,
    run_context,
    tool_names,
)
from tests.helpers.agent_services import stub_service

CHART_GUIDE = charts_tools.instructions(run_context(bare_deps())) or ""
NETWORK_ID = "22222222-3333-4444-5555-666666666666"
DIRECTIVE = (
    f'::chart{{source="statistics" networks=\'["{NETWORK_ID}"]\' '
    'query=\'{"metric":"optimal_capacity"}\'}'
)


@pytest.fixture
def deps(engine_db) -> TurnDeps:
    deps = deps_for(engine_db)
    deps.project = ProjectDirInfo(
        project_id=str(deps.project_id),
        workflow_url="http://repo",
        workdir=f"/nonexistent/projects/{deps.project_id}",
    )
    return deps


def _rendered() -> ChartRenderResponse:
    return ChartRenderResponse.model_construct(
        definition=ChartDefinition(
            source="statistics",
            form="bar",
            query={"metric": "optimal_capacity"},
            networks=[NETWORK_ID],
        ),
        spec=None,
        networks=[],
        directive=DIRECTIVE,
        title="Capacity",
        lint=ChartLint(
            x="carrier",
            series=None,
            series_count=0,
            points=3,
            unit="GW",
            notes=[],
            facet=None,
            panels=1,
        ),
    )


async def test_list_chart_sources_wraps_the_registrys_listing(deps: TurnDeps) -> None:
    result = await charts_tools.list_chart_sources(run_context(deps))

    assert result == {
        "sources": [source.model_dump(mode="json") for source in source_infos()]
    }
    assert {s["name"] for s in result["sources"]} >= {"statistics"}


async def test_list_chart_sources_failure_is_an_error_result(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, charts_tools, "source_infos", raises=OSError("boom"))

    result = await charts_tools.list_chart_sources(run_context(deps))

    assert result == {"error": "list_chart_sources failed: boom"}


async def test_create_chart_renders_the_definition_and_drops_the_spec(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    render = stub_service(
        monkeypatch, charts_tools, "render_chart_response", returns=_rendered()
    )
    query = {"metric": "optimal_capacity"}

    result = await charts_tools.create_chart(
        run_context(deps), "statistics", [NETWORK_ID], query, form="bar"
    )

    project, request = render.args
    assert project.id == deps.project_id
    assert request == ChartRenderRequest(
        project_id=deps.project_id,
        source="statistics",
        form="bar",
        query=query,
        networks=[NETWORK_ID],
        facet=None,
    )
    assert "spec" not in result
    assert result["directive"] == DIRECTIVE
    assert result["definition"] == _rendered().definition.model_dump(mode="json")
    assert result["title"] == "Capacity"
    assert result["lint"]["unit"] == "GW"
    assert result["project_id"] == str(deps.project_id)


async def test_create_chart_passes_the_facet(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    render = stub_service(
        monkeypatch, charts_tools, "render_chart_response", returns=_rendered()
    )

    await charts_tools.create_chart(
        run_context(deps), "statistics", [NETWORK_ID], {}, form="bar", facet="network"
    )

    assert render.args[1].facet == "network"


async def test_create_chart_facet_is_null_when_omitted(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    render = stub_service(
        monkeypatch, charts_tools, "render_chart_response", returns=_rendered()
    )

    await charts_tools.create_chart(run_context(deps), "statistics", [NETWORK_ID])

    assert render.args[1].facet is None
    assert render.args[1].form is None


async def test_create_chart_refusal_is_a_tool_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    detail = (
        "capacity_factor cannot be summed across components; "
        "filter components down to one, or set groupby=false"
    )
    stub_service(
        monkeypatch,
        charts_tools,
        "render_chart_response",
        raises=UnprocessableError(detail),
    )

    result = await charts_tools.create_chart(
        run_context(deps), "statistics", [NETWORK_ID]
    )

    assert result == {"error": detail}


async def test_create_chart_with_an_empty_source_is_a_validation_refusal(
    deps: TurnDeps,
) -> None:
    result = await charts_tools.create_chart(run_context(deps), "", [NETWORK_ID])

    assert "source" in result["error"]


async def test_a_disabled_user_cannot_render(
    engine_db, deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.models import User, UserStatus

    render = stub_service(
        monkeypatch, charts_tools, "render_chart_response", returns=_rendered()
    )
    user = engine_db.get(User, deps.user_id)
    user.status = UserStatus.DISABLED
    engine_db.commit()

    result = await charts_tools.create_chart(
        run_context(deps), "statistics", [NETWORK_ID]
    )

    assert result == {"error": "Your account is disabled"}
    assert not render.called


async def test_create_chart_result_fires_a_chart_event(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch, charts_tools, "render_chart_response", returns=_rendered()
    )
    result = await charts_tools.create_chart(
        run_context(deps), "statistics", [NETWORK_ID]
    )

    chart = effects.of(charts_tools.toolset.tools["create_chart"].tool_def)
    ref = ref_part(chart, result)
    assert ref is not None
    assert isinstance(ref.part, ChartPart)
    assert ref.part.directive == result["directive"]
    assert ref.part.title == result["title"]
    assert str(ref.part.project_id) == result["project_id"]
    assert ref.part.definition.source == "statistics"
    assert "lint" not in ref.part.model_dump()
    assert "lint" in result
    assert ref_part(chart, {"error": "x"}) is None


async def test_chart_tools_always_visible() -> None:
    assert {"list_chart_sources", "create_chart"} <= await tool_names(bare_deps())


async def test_instructions_contain_the_chart_guide(deps: TurnDeps) -> None:
    deps.exec = local_exec()
    instructions = await instructions_text(deps)

    assert CHART_GUIDE in instructions


def test_chart_guide_states_definitions_and_the_directive_contract() -> None:
    text = " ".join(CHART_GUIDE.split())
    assert "list_chart_sources" in text
    assert "query is the statistics source's query_schema" in text
    assert "directive is the full definition" in text
    assert "repairing a broken network path" in text


def test_chart_guide_states_the_encoding_rule_and_its_remedies() -> None:
    for kind in ("bar", "stacked_bar", "line", "area"):
        assert kind in CHART_GUIDE
    assert "duration_curve" in CHART_GUIDE
    assert "heatmap" in CHART_GUIDE
    assert "bus_carrier" in CHART_GUIDE
    assert "set groupby to false" in " ".join(CHART_GUIDE.split())
    assert "component is not a valid groupby value" in " ".join(CHART_GUIDE.split())
    assert "add component to groupby" not in CHART_GUIDE


async def test_chart_guide_present_without_exec_config(deps: TurnDeps) -> None:
    deps.exec = None

    instructions = await instructions_text(deps)

    assert CHART_GUIDE in instructions


async def test_chart_guide_lists_every_preset_rendered(deps: TurnDeps) -> None:
    instructions = await instructions_text(deps)

    for preset_id in PRESETS:
        assert preset_id in CHART_GUIDE
        assert preset_id in instructions
    assert "$presets" not in CHART_GUIDE
    assert "$presets" not in instructions
