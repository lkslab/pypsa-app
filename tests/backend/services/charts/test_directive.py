"""The directive grammar: attrs, leaf lines, entity refs and the chart directive."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    CHART_VARIANTS,
    StatisticsChart,
)
from pypsa_app.backend.schemas.directive import (
    ENTITY_REF_KINDS,
    chart_directive,
    definition_from_attrs,
    definition_payload,
    directive_networks,
    format_attrs,
    leaf_line,
    network_ref,
    parse_attrs,
    parse_chart_directives,
    parse_entity_ref_offsets,
    parse_leaf_lines,
    report_ref,
    run_ref,
)
from pypsa_app.backend.services.charts.definition import parse_definition, source_of


def _definition(**overrides: object) -> StatisticsChart:
    base = {
        "source": "statistics",
        "form": "bar",
        "query": {"metric": "optimal_capacity", "groupby": ["carrier"]},
        "networks": ["results/a.record"],
    }
    return StatisticsChart.model_validate({**base, **overrides})


def test_the_canonical_line() -> None:
    assert chart_directive(_definition()) == (
        '::chart{source="statistics" form="bar" networks=\'["results/a.record"]\' '
        'query=\'{"metric":"optimal_capacity","groupby":["carrier"]}\'}'
    )


def test_a_special_writes_its_form_and_omits_an_empty_query() -> None:
    definition = parse_definition({"source": "sankey", "networks": ["a.record"]})

    assert chart_directive(definition) == (
        '::chart{source="sankey" form="sankey" networks=\'["a.record"]\'}'
    )


@pytest.mark.parametrize("variant", CHART_VARIANTS, ids=source_of)
def test_every_variant_writes_its_form(variant: type) -> None:
    source = source_of(variant)
    query = {
        "statistics": {"metric": "prices"},
        "attribute": {"component": "Link", "attribute": "p0"},
        "grid": {"variable": "t2m", "x": "lon", "y": "lat"},
        "table": {"variable": "cost", "x": "technology"},
    }.get(source, {})
    bound = "files" if "files" in variant.model_fields else "networks"
    ids = ["a.record", "b.record"] if source == "compare" else ["a.record"]
    definition = parse_definition({"source": source, "query": query, bound: ids})

    [parsed] = parse_chart_directives(chart_directive(definition))

    assert parsed.attrs["source"] == source
    assert parsed.attrs["form"] == definition.form
    assert list(parsed.attrs)[:3] == ["source", "form", bound]


def test_the_query_carries_only_what_was_set() -> None:
    definition = parse_definition(
        {"source": "sankey", "query": {"threshold": 0.05}, "networks": ["a.record"]}
    )

    [parsed] = parse_chart_directives(chart_directive(definition))

    assert parsed.attrs["query"] == '{"threshold":0.05}'


def test_fold_and_marks_round_trip_after_facet() -> None:
    definition = _definition(
        form="duration_curve",
        facet="network",
        fold=3,
        marks={"mean": True, "above": [100]},
    )

    [parsed] = parse_chart_directives(chart_directive(definition))

    assert list(parsed.attrs)[3:] == ["query", "facet", "fold", "marks"]
    assert parsed.attrs["fold"] == "3"
    assert parsed.attrs["marks"] == '{"mean":true,"above":[100.0]}'
    back = parse_definition(
        {
            "source": parsed.attrs["source"],
            "form": parsed.attrs["form"],
            "networks": json.loads(parsed.attrs["networks"]),
            "query": json.loads(parsed.attrs["query"]),
            "facet": parsed.attrs["facet"],
            "fold": int(parsed.attrs["fold"]),
            "marks": json.loads(parsed.attrs["marks"]),
        }
    )
    assert back == definition


def test_unset_fold_and_marks_are_left_off() -> None:
    [parsed] = parse_chart_directives(chart_directive(_definition()))

    assert "fold" not in parsed.attrs
    assert "marks" not in parsed.attrs


def test_frame_attrs_follow_in_order() -> None:
    line = chart_directive(
        _definition(),
        {"width": "half", "credit": "me", "title": "T", "caption": "C"},
    )

    assert line.endswith('title="T" caption="C" credit="me" width="half"}')


def test_frame_values_are_escaped_and_round_trip() -> None:
    frame = {"title": 'He said "hi"\nthen \\ left', "caption": "it's"}

    [parsed] = parse_chart_directives(chart_directive(_definition(), frame))

    assert parsed.attrs["title"] == frame["title"]
    assert parsed.attrs["caption"] == frame["caption"]


@pytest.mark.parametrize(
    "path", ["a.record", "it's, {odd}.record", 'q"uote.record', "back\\slash.record"]
)
def test_networks_round_trip(path: str) -> None:
    definition = _definition(networks=[path, "b.record"])

    [parsed] = parse_chart_directives(chart_directive(definition))

    assert directive_networks(parsed.attrs) == [path, "b.record"]
    assert parsed.attrs["source"] == "statistics"
    assert parsed.attrs["form"] == "bar"


def test_directives_are_line_anchored_with_offsets() -> None:
    first = chart_directive(_definition())
    second = chart_directive(_definition(networks=["b.record"]))
    body = f"intro ::chart{{x=1}} text\n\n{first}\n\n:::row\n{second}\n:::\n"

    parsed = parse_chart_directives(body)

    assert [p.offset for p in parsed] == [body.index(first), body.index(second)]


def test_bare_values_parse() -> None:
    [parsed] = parse_chart_directives("::chart{source=sankey width=half}\n")

    assert parsed.attrs == {"source": "sankey", "width": "half"}


@pytest.mark.parametrize(
    "attrs",
    [
        {},
        {"networks": "not json"},
        {"networks": '{"a":1}'},
        {"networks": "[1,2]"},
        {"networks": '"a.record"'},
    ],
)
def test_malformed_networks_are_empty(attrs: dict[str, str]) -> None:
    assert directive_networks(attrs) == []


def test_the_facet_follows_the_query_and_round_trips() -> None:
    definition = _definition(facet="bus_carrier")

    line = chart_directive(definition)
    [parsed] = parse_chart_directives(line)

    assert list(parsed.attrs) == ["source", "form", "networks", "query", "facet"]
    assert parsed.attrs["facet"] == "bus_carrier"
    assert 'facet="bus_carrier"' in line
    assert "facet" not in chart_directive(_definition())


def test_parses_known_kinds_in_order_with_offsets() -> None:
    text = 'a :run{id="r1"} b :network{id="n1"} :report{id="p1"} :run{id="r1"}'

    refs = parse_entity_ref_offsets(text)

    assert [ref for _, ref in refs] == [
        ("run", "r1"),
        ("network", "n1"),
        ("report", "p1"),
        ("run", "r1"),
    ]
    assert refs[0][0] == text.index(":run")
    assert ENTITY_REF_KINDS == {"run", "network", "report"}


@pytest.mark.parametrize("text", [':task{id="x"} :run{}', ':run{id=""}', ":run{x=1}"])
def test_unknown_kind_and_missing_id_stay_literal(text: str) -> None:
    assert parse_entity_ref_offsets(text) == []


@pytest.mark.parametrize(
    "path",
    [
        'a/"q".record',
        "a/b\nc.record",
        "100%25.record",
        "it's.record",
        "b\\s.record",
        "x/y}.record",
    ],
)
def test_network_ref_round_trips_special_characters(path: str) -> None:
    text = f"see {network_ref(path)} here"

    assert [ref for _, ref in parse_entity_ref_offsets(text)] == [("network", path)]


def test_uuid_refs_round_trip() -> None:
    run_id, report_id = uuid4(), uuid4()

    refs = parse_entity_ref_offsets(f"{run_ref(run_id)} {report_ref(report_id)}")

    assert [r for _, r in refs] == [("run", str(run_id)), ("report", str(report_id))]
    assert run_ref(run_id) == f':run{{id="{run_id}"}}'


def test_attrs_round_trip_quotes_backslashes_and_newlines() -> None:
    attrs = {"a": 'say "hi"', "b": "it's\\ok\nnext", "c": ""}

    assert parse_attrs(format_attrs(attrs)) == attrs


def test_leaf_line_round_trips_bare_values_to_the_quoted_form() -> None:
    [leaf] = parse_leaf_lines("::note{a=1 b=two}\n", "note")

    assert leaf.attrs == {"a": "1", "b": "two"}
    assert leaf_line("note", leaf.attrs) == '::note{a="1" b="two"}'
    assert leaf_line("note", {}) == "::note"
    assert parse_leaf_lines("x\n::note\n", "note")[0].attrs == {}


def test_the_chart_directive_parses_back_to_the_same_attrs() -> None:
    line = chart_directive(_definition(), {"title": 'a "b"'})

    [parsed] = parse_leaf_lines(line, "chart")

    assert leaf_line("chart", parsed.attrs) == line


def test_leaf_lines_accept_crlf_line_endings() -> None:
    leaves = parse_leaf_lines('a\r\n::chart{id="x"}\r\nb\r\n::chart\r\n', "chart")

    assert [leaf.attrs for leaf in leaves] == [{"id": "x"}, {}]


def test_a_file_bound_directive_writes_files_in_place_of_networks() -> None:
    definition = parse_definition(
        {
            "source": "geometry",
            "files": ["inputs/regions.geojson", "inputs/costs.csv"],
            "query": {
                "value": "cost",
                "join": {"file": "inputs/costs.csv", "on": "name", "value": "cost"},
            },
        }
    )

    [parsed] = parse_chart_directives(chart_directive(definition))

    assert list(parsed.attrs)[:4] == ["source", "form", "files", "query"]
    assert "networks" not in parsed.attrs
    assert json.loads(parsed.attrs["files"]) == definition.files
    assert directive_networks(parsed.attrs) == []
    back = parse_definition(
        {
            "source": parsed.attrs["source"],
            "form": parsed.attrs["form"],
            "files": json.loads(parsed.attrs["files"]),
            "query": json.loads(parsed.attrs["query"]),
        }
    )
    assert back == definition


def test_a_table_directive_keeps_its_facet() -> None:
    definition = parse_definition(
        {
            "source": "table",
            "files": ["costs.csv"],
            "query": {"variable": "cost", "x": "technology"},
            "facet": "region",
        }
    )

    [parsed] = parse_chart_directives(chart_directive(definition))

    assert parsed.attrs["facet"] == "region"
    assert parsed.attrs["files"] == '["costs.csv"]'


def test_definition_from_attrs_inverts_chart_directive() -> None:
    definition = _definition(
        form="duration_curve",
        facet="network",
        fold=3,
        marks={"mean": True, "above": [100]},
    )
    frame = {"title": 'A "T"', "caption": "C", "width": "half"}

    [parsed] = parse_chart_directives(chart_directive(definition, frame))
    back, back_frame = definition_from_attrs(parsed.attrs)

    assert back == definition
    assert back_frame == frame


def test_definition_from_attrs_round_trips_a_file_bound_variant() -> None:
    definition = parse_definition(
        {
            "source": "table",
            "query": {"variable": "cost", "x": "technology"},
            "files": ["a.csv"],
        }
    )

    [parsed] = parse_chart_directives(chart_directive(definition))

    assert definition_from_attrs(parsed.attrs) == (definition, {})


@pytest.mark.parametrize("attr", ["networks", "query"])
def test_definition_from_attrs_names_a_malformed_json_attr(attr: str) -> None:
    [parsed] = parse_chart_directives(chart_directive(_definition()))
    parsed.attrs[attr] = "{nope"

    with pytest.raises(UnprocessableError, match=attr):
        definition_from_attrs(parsed.attrs)


def test_definition_from_attrs_refuses_an_invalid_definition() -> None:
    with pytest.raises(UnprocessableError, match="chart definition"):
        definition_from_attrs({"source": "statistics", "networks": "[]"})


STYLE = {"colors": {"wind": "blue"}, "lines": [{"value": 5.5, "axis": "y"}]}
ECHARTS = {"grid": {"top": 40}}


def test_style_and_echarts_follow_marks_as_compact_json_and_round_trip() -> None:
    definition = _definition(
        form="duration_curve", marks={"mean": True}, style=STYLE, echarts=ECHARTS
    )

    [parsed] = parse_chart_directives(chart_directive(definition))

    assert list(parsed.attrs)[-3:] == ["marks", "style", "echarts"]
    assert json.loads(parsed.attrs["style"]) == {
        "colors": {"wind": "blue"},
        "lines": [{"value": 5.5, "axis": "y"}],
    }
    assert parsed.attrs["echarts"] == '{"grid":{"top":40}}'
    assert definition_from_attrs(parsed.attrs) == (definition, {})


def test_unset_and_empty_style_and_echarts_are_left_off() -> None:
    for definition in (_definition(), _definition(style=None, echarts={})):
        [parsed] = parse_chart_directives(chart_directive(definition))
        assert "style" not in parsed.attrs
        assert "echarts" not in parsed.attrs


@pytest.mark.parametrize("attr", ["style", "echarts"])
def test_a_malformed_style_or_echarts_attr_is_named(attr: str) -> None:
    [parsed] = parse_chart_directives(chart_directive(_definition()))
    parsed.attrs[attr] = "{nope"

    with pytest.raises(UnprocessableError, match=attr):
        definition_from_attrs(parsed.attrs)


def test_definition_payload_dumps_style_as_set() -> None:
    payload = definition_payload(_definition(style=STYLE, echarts=ECHARTS))

    assert payload["style"] == STYLE
    assert payload["echarts"] == ECHARTS
