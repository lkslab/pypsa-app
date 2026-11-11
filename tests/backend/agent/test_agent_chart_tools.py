"""Chart tools: create_chart over the app's chart services, and the family
prose rendered from the chart catalog.
"""

import string

import pytest

from pypsa_app.backend.agent import charts_tools, effects
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.events import ref_part
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.agent import ChartPart
from pypsa_app.backend.schemas.charts import (
    CHART_VARIANTS,
    MAX_NETWORKS,
    ChartLint,
    ChartRenderResponse,
    Encoding,
    StatisticsChart,
    TableData,
)
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.charts.definition import source_of
from pypsa_app.backend.services.charts.encoding import MAX_SERIES
from pypsa_app.backend.services.charts.limits import MAX_PANELS
from pypsa_app.backend.services.charts.presets import PRESETS, presets_prose
from recordstats import METRICS, StatisticsParams
from tests.support.agent import (
    bare_deps,
    deps_for,
    instructions_text,
    local_exec,
    run_context,
    tool_names,
)
from tests.support.agent_services import stub_service

RAW_GUIDE = TREE.family("charts")
CHART_GUIDE = charts_tools.instructions(run_context(bare_deps())) or ""
NETWORK_ID = "22222222-3333-4444-5555-666666666666"
DIRECTIVE = (
    f'::chart{{source="statistics" form="bar" networks=\'["{NETWORK_ID}"]\' '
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


def _definition(**overrides: object) -> StatisticsChart:
    return StatisticsChart.model_validate(
        {
            "source": "statistics",
            "form": "bar",
            "query": {"metric": "optimal_capacity"},
            "networks": [NETWORK_ID],
            **overrides,
        }
    )


def _rendered() -> ChartRenderResponse:
    return ChartRenderResponse(
        definition=_definition(),
        data=TableData(
            columns=["carrier", "value"],
            rows=[["wind", 1.0], ["solar", 2.0], ["gas", 3.0]],
            encoding=Encoding(x="carrier"),
        ),
        unit="GW",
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


async def test_create_chart_renders_the_definition_and_drops_the_data(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    render = stub_service(
        monkeypatch, charts_tools, "render_chart_response", returns=_rendered()
    )
    definition = _definition()

    result = await charts_tools.create_chart(run_context(deps), definition)

    project, passed = render.args
    assert project.id == deps.project_id
    assert passed is definition
    assert set(result) == {"definition", "directive", "title", "lint", "project_id"}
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

    await charts_tools.create_chart(run_context(deps), _definition(facet="network"))

    assert render.args[1].facet == "network"


def test_chart_prose_and_tool_docstring_name_fold() -> None:
    assert "fold" in CHART_GUIDE
    assert "`fold`" in (charts_tools.create_chart.__doc__ or "")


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

    result = await charts_tools.create_chart(run_context(deps), _definition())

    assert result == {"error": detail}


async def test_create_chart_with_a_facet_on_a_heatmap_is_refused(
    deps: TurnDeps,
) -> None:
    definition = StatisticsChart(
        source="statistics",
        form="heatmap",
        query=StatisticsParams(metric="prices"),
        networks=[NETWORK_ID],
        facet="carrier",
    )

    result = await charts_tools.create_chart(run_context(deps), definition)

    assert set(result) == {"error"}
    assert "form 'heatmap' draws no facets" in result["error"]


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

    result = await charts_tools.create_chart(run_context(deps), _definition())

    assert result == {"error": "Your account is disabled"}
    assert not render.called


async def test_create_chart_result_fires_a_chart_event(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch, charts_tools, "render_chart_response", returns=_rendered()
    )
    result = await charts_tools.create_chart(run_context(deps), _definition())

    chart = effects.of(charts_tools.toolset.tools["create_chart"].tool_def)
    ref = ref_part(chart, result)
    assert ref is not None
    assert isinstance(ref.part, ChartPart)
    assert ref.part.directive == result["directive"]
    assert ref.part.title == result["title"]
    assert str(ref.part.project_id) == result["project_id"]
    assert isinstance(ref.part.definition, StatisticsChart)
    assert ref.part.definition.source == "statistics"
    assert "lint" not in ref.part.model_dump()
    assert "lint" in result
    assert ref_part(chart, {"error": "x"}) is None


def test_create_chart_takes_the_definition_union() -> None:
    schema = charts_tools.toolset.tools["create_chart"].tool_def.parameters_json_schema

    assert set(schema["required"]) == {"definition"}
    definition = schema["properties"]["definition"]
    if "$ref" in definition:
        definition = schema["$defs"][definition["$ref"].rsplit("/", 1)[-1]]
    assert definition.get("discriminator", {}).get("propertyName") == "source"
    assert len(definition["oneOf"]) == 6


async def test_chart_tools_always_visible() -> None:
    names = await tool_names(bare_deps())

    assert "create_chart" in names
    assert "list_chart_sources" not in names


async def test_instructions_contain_the_chart_guide(deps: TurnDeps) -> None:
    deps.exec = local_exec()
    instructions = await instructions_text(deps)

    assert CHART_GUIDE in instructions


def test_instructions_render_the_catalog_into_the_family_text() -> None:
    expected = string.Template(RAW_GUIDE).substitute(
        catalog=charts_tools.catalog(), presets=presets_prose()
    )

    assert CHART_GUIDE == expected
    assert RAW_GUIDE.count("$catalog") == 1
    assert RAW_GUIDE.count("$presets") == 1
    assert "$catalog" not in CHART_GUIDE
    assert "\n\n\n" not in CHART_GUIDE


def test_catalog_lists_every_variant_in_order_with_its_forms_and_bound() -> None:
    blocks = charts_tools.catalog().split("\n\n")
    assert len(blocks) == len(CHART_VARIANTS) + 1

    for variant, block in zip(CHART_VARIANTS, blocks, strict=False):
        heading, *forms = block.splitlines()
        assert heading.startswith(f"{source_of(variant)}: ")
        assert variant.DESCRIPTION in heading
        bound = variant.model_fields["networks"].metadata[-1].max_length
        assert (
            "draws one network" if bound == 1 else f"draws up to {bound} networks"
        ) in heading
        assert len(forms) == len(variant.FORMS)
        for line, (form, rule) in zip(forms, variant.FORMS.items(), strict=True):
            assert line.startswith(f"- {form}: {rule.description}")
            assert ("needs time" in line) == rule.needs_time
            assert ("facets" in line) == rule.facets
    assert f"draws up to {MAX_NETWORKS} networks" in blocks[0]


def test_catalog_states_the_limits_and_the_non_additive_metrics() -> None:
    limits = charts_tools.catalog().split("\n\n")[-1]
    intensive = ", ".join(
        sorted(name for name, spec in METRICS.items() if not spec.additive)
    )

    assert f"at most {MAX_SERIES} series" in limits
    assert f"at most {MAX_PANELS} panels" in limits
    assert f"at most {MAX_NETWORKS} networks" in limits
    assert f"cannot be summed across components: {intensive}" in limits
    assert intensive == "capacity_factor, market_value, prices"


def test_rendered_guide_names_every_source_form_limit_and_intensive_metric() -> None:
    for variant in CHART_VARIANTS:
        assert source_of(variant) in CHART_GUIDE
        for form in variant.FORMS:
            assert f"- {form}: " in CHART_GUIDE
    assert str(MAX_SERIES) in CHART_GUIDE
    assert str(MAX_PANELS) in CHART_GUIDE
    assert str(MAX_NETWORKS) in CHART_GUIDE
    for name, spec in METRICS.items():
        if not spec.additive:
            assert name in CHART_GUIDE


def test_the_toolset_raises_its_retry_cap_for_schema_refusals() -> None:
    assert charts_tools.toolset.max_retries == 3


def test_the_markdown_keeps_no_hand_list_of_the_catalog() -> None:
    for word in (
        "sankey",
        "cost_treemap",
        "capacity_map",
        "conversion_graph",
        "capacity_factor",
        "market_value",
        "24",
        "9 panels",
        "list_chart_sources",
    ):
        assert word not in RAW_GUIDE, word
    assert "schema carries that compatibility table" not in RAW_GUIDE


def test_chart_guide_states_definitions_and_the_directive_contract() -> None:
    text = " ".join(CHART_GUIDE.split())
    assert "query is the statistics source's query" in text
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
