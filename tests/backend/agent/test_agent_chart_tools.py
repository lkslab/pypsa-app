"""Chart tools: create_chart over the app's chart services, and the family
prose rendered from the chart catalog.
"""

import dataclasses
import string
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from pypsa_app.backend.agent import charts_tools, effects
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.events import ref_parts
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.agent import ChartPart
from pypsa_app.backend.schemas.chart_inputs import (
    CsvColumn,
    CsvDescription,
    RasterDescription,
    RasterValue,
)
from pypsa_app.backend.schemas.charts import (
    CHART_VARIANTS,
    MAX_MEMBERS,
    MAX_NETWORKS,
    ChartLint,
    ChartRenderResponse,
    Encoding,
    StatisticsChart,
    TableData,
)
from pypsa_app.backend.schemas.directive import chart_directive, definition_payload
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.charts.catalogue import ENTRIES
from pypsa_app.backend.services.charts.definition import parse_definition, source_of
from pypsa_app.backend.services.charts.encoding import MAX_SERIES
from pypsa_app.backend.services.charts.limits import MAX_PANELS
from pypsa_app.backend.services.charts.presets import PRESETS, presets_prose
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.services.projects.file_state import FileState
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
        monkeypatch, charts_tools, "render_chart_request", returns=_rendered()
    )
    definition = _definition()

    result = await charts_tools.create_chart(run_context(deps), definition)

    _db, project, passed = render.args
    assert project.id == deps.project_id
    assert passed is definition
    assert set(result) == {
        "chart_id",
        "definition",
        "directive",
        "title",
        "lint",
        "project_id",
    }
    assert result["directive"] == DIRECTIVE
    assert result["definition"] == definition_payload(_rendered().definition)
    assert result["definition"]["query"] == {"metric": "optimal_capacity"}
    assert result["title"] == "Capacity"
    assert result["lint"]["unit"] == "GW"
    assert result["lint"]["sample"] == {
        "columns": ["carrier", "value"],
        "rows": [["wind", 1.0], ["solar", 2.0], ["gas", 3.0]],
        "total": 3,
    }
    assert result["project_id"] == str(deps.project_id)


async def test_create_chart_accepts_a_compare_definition(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    render = stub_service(
        monkeypatch, charts_tools, "render_chart_request", returns=_rendered()
    )
    definition = parse_definition(
        {"source": "compare", "networks": [NETWORK_ID, "b"], "form": "delta"}
    )

    result = await charts_tools.create_chart(run_context(deps), definition)

    assert render.args[2] is definition
    assert "error" not in result


async def test_create_chart_passes_the_facet(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    render = stub_service(
        monkeypatch, charts_tools, "render_chart_request", returns=_rendered()
    )

    await charts_tools.create_chart(run_context(deps), _definition(facet="network"))

    assert render.args[2].facet == "network"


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
        "render_chart_request",
        raises=UnprocessableError(detail),
    )

    result = await charts_tools.create_chart(run_context(deps), _definition())

    assert result == {"error": detail}


def test_a_facet_on_a_heatmap_is_refused_before_the_tool_runs() -> None:
    with pytest.raises(ValidationError, match="form 'heatmap' draws no facets"):
        StatisticsChart(
            source="statistics",
            form="heatmap",
            query=StatisticsParams(metric="prices"),
            networks=[NETWORK_ID],
            facet="carrier",
        )


async def test_a_disabled_user_cannot_render(
    engine_db, deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.models import User, UserStatus

    render = stub_service(
        monkeypatch, charts_tools, "render_chart_request", returns=_rendered()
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
    stub_service(monkeypatch, charts_tools, "render_chart_request", returns=_rendered())
    result = await charts_tools.create_chart(run_context(deps), _definition())

    chart = effects.of(charts_tools.toolset.tools["create_chart"].tool_def)
    (ref,) = ref_parts(chart, result)
    assert isinstance(ref.part, ChartPart)
    assert "directive" not in ref.part.model_dump()
    assert ref.part.title == result["title"]
    assert str(ref.part.project_id) == result["project_id"]
    assert isinstance(ref.part.definition, StatisticsChart)
    assert ref.part.definition.source == "statistics"
    assert "lint" not in ref.part.model_dump()
    assert "lint" in result
    assert ref.part.chart_id == result["chart_id"]
    assert ref_parts(chart, {"error": "x"}) == []


async def test_create_chart_uses_the_tool_call_id_as_chart_id(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, charts_tools, "render_chart_request", returns=_rendered())
    ctx = dataclasses.replace(run_context(deps), tool_call_id="call_abc")

    result = await charts_tools.create_chart(ctx, _definition())

    assert result["chart_id"] == "call_abc"


async def test_create_chart_mints_a_chart_id_without_a_tool_call_id(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, charts_tools, "render_chart_request", returns=_rendered())
    ctx = run_context(deps)
    assert ctx.tool_call_id is None

    first = await charts_tools.create_chart(ctx, _definition())
    second = await charts_tools.create_chart(ctx, _definition())

    assert len(first["chart_id"]) == 32
    assert first["chart_id"] != second["chart_id"]


def test_a_stored_chart_part_without_chart_id_still_validates() -> None:
    part = ChartPart.model_validate(
        {
            "type": "chart",
            "project_id": str(uuid4()),
            "definition": _definition().model_dump(mode="json"),
            "title": "Capacity",
        }
    )

    assert part.chart_id is None


def test_create_chart_takes_the_definition_union() -> None:
    schema = charts_tools.toolset.tools["create_chart"].tool_def.parameters_json_schema

    assert set(schema["required"]) == {"definition"}
    definition = schema["properties"]["definition"]
    if "$ref" in definition:
        definition = schema["$defs"][definition["$ref"].rsplit("/", 1)[-1]]
    assert definition.get("discriminator", {}).get("propertyName") == "source"
    assert len(definition["oneOf"]) == len(CHART_VARIANTS)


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
        catalog=charts_tools.catalog(),
        presets=presets_prose(),
        figures=charts_tools.figures(),
    )

    assert CHART_GUIDE == expected
    assert RAW_GUIDE.count("$catalog") == 1
    assert RAW_GUIDE.count("$figures") == 1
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
        field = "files" if "files" in variant.model_fields else "networks"
        noun = "file" if field == "files" else "network"
        bound = variant.model_fields[field].metadata[-1].max_length
        verb = "binds" if field == "files" else "draws"
        assert (
            f"{verb} one {noun}" if bound == 1 else f"{verb} up to {bound} {noun}s"
        ) in heading
        assert len(forms) == len(variant.FORMS)
        for line, (form, rule) in zip(forms, variant.FORMS.items(), strict=True):
            assert line.startswith(f"- {form}: {rule.description}")
            assert ("needs time" in line) == rule.needs_time
            assert ("facets" in line) == rule.facets
    assert f"draws up to {MAX_NETWORKS} networks" in blocks[0]


def test_catalog_lists_the_compare_block_with_its_forms_and_twelve_members() -> None:
    block = next(
        b for b in charts_tools.catalog().split("\n\n") if b.startswith("compare: ")
    )
    assert MAX_MEMBERS == 12
    assert "draws up to 12 networks" in block
    for form in ("stacked", "delta", "dots", "lines", "scorecard"):
        assert f"- {form}: " in block


def test_catalog_states_the_limits_and_the_non_additive_metrics() -> None:
    limits = charts_tools.catalog().split("\n\n")[-1]
    intensive = ", ".join(
        sorted(name for name, spec in METRICS.items() if not spec.additive)
    )

    assert f"at most {MAX_SERIES} series" in limits
    assert f"at most {MAX_PANELS} panels" in limits
    assert f"at most {MAX_NETWORKS} networks on one chart" in limits
    assert f"({MAX_MEMBERS} members on compare)" in limits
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
        "24 series",
        "9 panels",
        "list_chart_sources",
        *(entry.slug for entry in ENTRIES),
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


async def test_place_charts_touches_boards_and_declares_the_chart_ref_part() -> None:
    from pypsa_app.backend.schemas.agent import ChartRefPart

    tool = charts_tools.toolset.tools["place_charts"].tool_def
    declared = effects.of(tool)

    assert declared.touches == ("boards",)
    assert declared.part is ChartRefPart


def test_figures_lists_one_line_per_catalogue_entry_in_order() -> None:
    lines = charts_tools.figures().split("\n")

    assert [line.split(":")[0] for line in lines] == [f"- {e.slug}" for e in ENTRIES]
    assert lines[0] == f"- {ENTRIES[0].slug}: {ENTRIES[0].title}. {ENTRIES[0].role}"


def test_the_family_text_carries_the_slugs_and_the_figure_rule() -> None:
    text = " ".join(CHART_GUIDE.split()).lower()

    for entry in ENTRIES:
        assert f"- {entry.slug}: " in CHART_GUIDE
    assert "$figures" not in CHART_GUIDE
    for anchor in (
        "at most one unasked figure",
        "already pointed at",
        "scoping",
        "asked for no figures",
    ):
        assert anchor in text, anchor


def test_the_family_text_explains_the_adjust_loop() -> None:
    assert "read_chart" in CHART_GUIDE
    for message in (
        'Adjust the chat chart "<title>" (chart <chartId>): <text>',
        (
            'Adjust the figure "<title>" on <boardName> '
            "(board <kind> <scopeId>, entry <entryId>): <text>"
        ),
        (
            'Adjust the chart "<title>" in report <reportName> '
            "(report <slug>, chart <n>): <text>"
        ),
    ):
        assert message in " ".join(CHART_GUIDE.split()), message


def test_place_charts_schema_offers_both_item_shapes() -> None:
    tool = charts_tools.toolset.tools["place_charts"].tool_def
    schema = tool.parameters_json_schema

    def resolve(node: dict) -> dict:
        ref = node.get("$ref")
        return schema["$defs"][ref.rsplit("/", 1)[1]] if ref else node

    item = resolve(schema["properties"]["items"]["items"])
    branches = item.get("anyOf") or item.get("oneOf")
    assert branches, item
    shapes = [set(resolve(b)["properties"]) for b in branches]
    assert any("definition" in s for s in shapes)
    assert {"entry"} in shapes


async def test_place_charts_entry_item_returns_the_placed_shape(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.agent import ChartRefPart
    from pypsa_app.backend.schemas.boards import PlacedEntry, PlaceEntry
    from pypsa_app.backend.services import boards

    placed = [
        PlacedEntry(
            entry_id="emissions",
            title="Emissions",
            gist=None,
            origin="catalogue",
            existing=True,
        )
    ]
    stub = stub_service(monkeypatch, boards, "place_charts", returns=placed)
    items = [PlaceEntry(entry="emissions")]

    result = await charts_tools.place_charts(
        run_context(deps), items, network="results/base.record"
    )

    assert stub.args[4] == items
    assert result["placed"][0]["entry_id"] == "emissions"
    assert result["placed"][0]["existing"] is True
    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    assert declared.touches == ("boards",)
    parts = ref_parts(declared, result)
    assert [type(p.part) for p in parts] == [ChartRefPart]


async def test_place_charts_returns_the_placed_entries_and_one_part_each(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.agent import ChartRefPart
    from pypsa_app.backend.schemas.boards import PlaceDefinition, PlacedEntry
    from pypsa_app.backend.services import boards

    placed = [
        PlacedEntry(
            entry_id=f"e{i}", title=f"T{i}", gist=None, origin="asked", existing=i == 1
        )
        for i in range(2)
    ]
    stub = stub_service(monkeypatch, boards, "place_charts", returns=placed)
    items = [
        PlaceDefinition(definition=_definition()),
        PlaceDefinition(definition=_definition()),
    ]

    result = await charts_tools.place_charts(
        run_context(deps), items, network="results/base.record"
    )

    assert stub.args[2:5] == ("network", "results/base.record", items)
    assert stub.args[5] == deps.message_id
    assert [p["entry_id"] for p in result["placed"]] == ["e0", "e1"]
    assert result["placed"][1]["existing"] is True
    assert result["placed"][0]["scope_kind"] == "network"
    assert result["placed"][0]["scope_id"] == "results/base.record"
    assert result["placed"][0]["project_id"] == deps.project.project_id
    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    parts = ref_parts(declared, result)
    assert [type(p.part) for p in parts] == [ChartRefPart, ChartRefPart]
    assert [p.part.entry_id for p in parts] == ["e0", "e1"]  # type: ignore[union-attr]


async def test_place_charts_refusal_is_an_error_with_no_part(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.boards import PlaceDefinition
    from pypsa_app.backend.services import boards

    stub_service(
        monkeypatch,
        boards,
        "place_charts",
        raises=UnprocessableError("bad item"),
    )

    result = await charts_tools.place_charts(
        run_context(deps), [PlaceDefinition(definition=_definition())], network="n"
    )

    assert "error" in result
    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    assert ref_parts(declared, result) == []


async def test_place_charts_on_a_run_carries_the_run_scope(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.boards import PlaceDefinition, PlacedEntry
    from pypsa_app.backend.services import boards

    placed = [
        PlacedEntry(entry_id="e0", title="T", gist=None, origin="asked", existing=False)
    ]
    stub = stub_service(monkeypatch, boards, "place_charts", returns=placed)
    run_id = "11111111-2222-3333-4444-555555555555"
    items = [PlaceDefinition(definition=_definition())]

    result = await charts_tools.place_charts(
        run_context(deps), items, run=run_id.upper()
    )

    assert stub.args[2:5] == ("run", run_id, items)
    assert result["placed"][0]["scope_kind"] == "run"
    assert result["placed"][0]["scope_id"] == run_id
    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    (part,) = ref_parts(declared, result)
    assert part.part.scope_kind == "run"  # type: ignore[union-attr]
    assert part.part.scope_id == run_id  # type: ignore[union-attr]


async def test_place_charts_on_a_compare_carries_the_compare_scope(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.boards import PlaceDefinition, PlacedEntry
    from pypsa_app.backend.services import boards

    placed = [
        PlacedEntry(entry_id="e0", title="T", gist=None, origin="asked", existing=False)
    ]
    stub = stub_service(monkeypatch, boards, "place_charts", returns=placed)
    run_id = "11111111-2222-3333-4444-555555555555"
    items = [PlaceDefinition(definition=_definition())]

    result = await charts_tools.place_charts(
        run_context(deps), items, compare=run_id.upper()
    )

    assert stub.args[2:5] == ("compare", run_id, items)
    assert result["placed"][0]["scope_kind"] == "compare"
    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    (part,) = ref_parts(declared, result)
    assert part.part.scope_kind == "compare"  # type: ignore[union-attr]
    assert part.part.scope_id == run_id  # type: ignore[union-attr]


async def test_place_charts_refuses_a_statistics_definition_on_compare(
    engine_db, deps: TurnDeps, project_row
) -> None:
    import uuid

    from pypsa_app.backend.schemas.boards import PlaceDefinition
    from tests.support.agent_monitors import add_run

    run = add_run(engine_db, project=project_row, run_id=uuid.uuid4())

    result = await charts_tools.place_charts(
        run_context(deps),
        [PlaceDefinition(definition=_definition())],
        compare=str(run.id),
    )

    assert "error" in result
    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    assert ref_parts(declared, result) == []


@pytest.mark.parametrize(
    "targets",
    [
        {},
        {"network": "n", "run": "11111111-2222-3333-4444-555555555555"},
        {"map": True, "run": "11111111-2222-3333-4444-555555555555"},
        {"map": True, "network": "n"},
        {
            "run": "11111111-2222-3333-4444-555555555555",
            "compare": "11111111-2222-3333-4444-555555555555",
        },
    ],
)
async def test_place_charts_needs_exactly_one_target(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch, targets: dict[str, Any]
) -> None:
    from pypsa_app.backend.schemas.boards import PlaceDefinition
    from pypsa_app.backend.services import boards

    stub = stub_service(monkeypatch, boards, "place_charts", returns=[])

    result = await charts_tools.place_charts(
        run_context(deps), [PlaceDefinition(definition=_definition())], **targets
    )

    assert "error" in result
    assert stub.calls == []


async def test_place_charts_on_the_map_carries_the_map_scope(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.boards import PlaceDefinition, PlacedEntry
    from pypsa_app.backend.services import boards

    placed = [
        PlacedEntry(entry_id="e0", title="T", gist=None, origin="asked", existing=False)
    ]
    stub = stub_service(monkeypatch, boards, "place_charts", returns=placed)
    items = [PlaceDefinition(definition=_definition())]
    project_id = str(deps.project.project_id)

    result = await charts_tools.place_charts(run_context(deps), items, map=True)

    assert stub.args[2:5] == ("map", project_id, items)
    assert stub.args[5] == deps.message_id
    assert result["placed"][0]["origin"] == "asked"
    assert result["placed"][0]["scope_kind"] == "map"
    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    (part,) = ref_parts(declared, result)
    assert part.part.scope_kind == "map"  # type: ignore[union-attr]
    assert part.part.scope_id == project_id  # type: ignore[union-attr]


async def test_place_charts_on_the_map_refuses_a_table_chart(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.boards import PlaceDefinition
    from pypsa_app.backend.services import boards

    stub_service(
        monkeypatch,
        boards,
        "place_charts",
        raises=UnprocessableError("the map takes file-bound grid and geometry"),
    )

    result = await charts_tools.place_charts(
        run_context(deps), [PlaceDefinition(definition=_definition())], map=True
    )

    assert "error" in result
    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    assert ref_parts(declared, result) == []


_FILE_DEFINITION = {"source": "grid", "query": {}, "files": ["cutouts/wind.nc"]}


async def test_create_chart_with_a_file_bound_definition_returns_the_directive(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    definition = parse_definition(_FILE_DEFINITION)
    rendered = _rendered().model_copy(
        update={"definition": definition, "directive": chart_directive(definition)}
    )
    stub_service(monkeypatch, charts_tools, "render_chart_request", returns=rendered)

    result = await charts_tools.create_chart(run_context(deps), definition)

    assert result["directive"].startswith('::chart{source="grid"')
    assert "cutouts/wind.nc" in result["directive"]


@pytest.mark.parametrize(
    ("state", "hint"),
    [
        ("remote", "fetch_files(['cutouts/wind.nc'])"),
        ("filling", "again shortly"),
        ("live", "wait for the run"),
        ("too_large", "unavailable"),
        ("missing", "unavailable"),
    ],
)
async def test_create_chart_on_an_unservable_file_returns_state_and_hint(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch, state: str, hint: str
) -> None:
    cls, detail = files.STATE_ERRORS[state]
    error = cls(f"{detail}: cutouts/wind.nc")
    error.file_state = FileState("cutouts/wind.nc", state, size=5, source="slurm")
    stub_service(monkeypatch, charts_tools, "render_chart_request", raises=error)

    result = await charts_tools.create_chart(
        run_context(deps), parse_definition(_FILE_DEFINITION)
    )

    assert (result["state"], result["path"]) == (state, "cutouts/wind.nc")
    assert hint in result["hint"]
    assert "cutouts/wind.nc" in result["error"]


async def test_describe_file_returns_the_description(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    description = CsvDescription(
        columns=[CsvColumn(name="a", dtype="int")], rows=1, sample=[{"a": 1}]
    )
    stub_service(monkeypatch, charts_tools, "describe_input", returns=description)

    result = await charts_tools.describe_file(run_context(deps), "data/a.csv")

    assert result["kind"] == "csv"
    assert result["rows"] == 1


async def test_describe_file_on_a_remote_file_returns_state_and_hint(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    cls, detail = files.STATE_ERRORS["remote"]
    error = cls(f"{detail}: cutouts/wind.nc")
    error.file_state = FileState("cutouts/wind.nc", "remote", size=5, source="slurm")
    stub_service(monkeypatch, charts_tools, "describe_input", raises=error)

    result = await charts_tools.describe_file(run_context(deps), "cutouts/wind.nc")

    assert (result["state"], result["path"]) == ("remote", "cutouts/wind.nc")
    assert "fetch_files(['cutouts/wind.nc'])" in result["hint"]


async def test_describe_file_on_a_tif_returns_the_raster_kind(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    description = RasterDescription(
        bands=1,
        dtype="uint8",
        crs="EPSG:3035",
        width=4,
        height=3,
        pixel_size=(100.0, 100.0),
        bounds=(0.0, 0.0, 400.0, 300.0),
        bbox=(10.0, 50.0, 10.1, 50.1),
        nodata=None,
        values=[RasterValue(value=1, count=12)],
        values_truncated=False,
    )
    stub_service(monkeypatch, charts_tools, "describe_input", returns=description)

    result = await charts_tools.describe_file(run_context(deps), "data/x.tif")

    assert result["kind"] == "raster"
    assert result["values"] == [{"value": 1.0, "count": 12}]


async def test_describe_file_on_a_remote_tif_returns_state_and_hint(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    cls, detail = files.STATE_ERRORS["remote"]
    error = cls(f"{detail}: data/x.tif")
    error.file_state = FileState("data/x.tif", "remote", size=5, source="slurm")
    stub_service(monkeypatch, charts_tools, "describe_input", raises=error)

    result = await charts_tools.describe_file(run_context(deps), "data/x.tif")

    assert (result["state"], result["path"]) == ("remote", "data/x.tif")
    assert "fetch_files(['data/x.tif'])" in result["hint"]


async def test_the_charts_text_names_geotiff_grids() -> None:
    for word in ("GeoTIFF", "band", "classes", "remote until"):
        assert word in RAW_GUIDE


async def test_describe_file_refuses_an_unsupported_suffix(deps: TurnDeps) -> None:
    result = await charts_tools.describe_file(run_context(deps), "notes.txt")

    assert "NetCDF, GeoTIFF, GeoJSON or CSV" in result["error"]
    assert "state" not in result


async def test_the_instructions_teach_describe_file_before_drawing(
    deps: TurnDeps,
) -> None:
    assert "describe_file" in await instructions_text(deps)
    assert "describe_file" in charts_tools.toolset.tools


def test_read_chart_touches_nothing_and_declares_no_part() -> None:
    declared = effects.of(charts_tools.toolset.tools["read_chart"].tool_def)

    assert declared.touches == ()
    assert declared.part is None


def test_read_chart_schema_is_a_union_discriminated_on_surface() -> None:
    schema = charts_tools.toolset.tools["read_chart"].tool_def.parameters_json_schema

    ref = schema["properties"]["ref"]
    assert ref["discriminator"]["propertyName"] == "surface"
    assert len(ref["oneOf"]) == 3


async def test_read_chart_returns_the_service_result(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.agent import ChatChartRef
    from pypsa_app.backend.services.agent import chart_readback

    answer = {"surface": "chat", "chart": "c1", "definition": {}}
    stub = stub_service(
        monkeypatch, chart_readback, "read_chart_action", returns=answer
    )
    ref = ChatChartRef(surface="chat", chart="c1")

    result = await charts_tools.read_chart(run_context(deps), ref)

    assert result == answer
    assert stub.args[2:] == (deps.session_id, deps.focused_report_id, ref)


async def test_read_chart_refusal_is_a_tool_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.errors import NotFoundError
    from pypsa_app.backend.schemas.agent import ChatChartRef
    from pypsa_app.backend.services.agent import chart_readback

    stub_service(
        monkeypatch,
        chart_readback,
        "read_chart_action",
        raises=NotFoundError("Chart 'x' is not in this chat."),
    )

    result = await charts_tools.read_chart(
        run_context(deps), ChatChartRef(surface="chat", chart="x")
    )

    assert result == {"error": "Chart 'x' is not in this chat."}
