"""The inline `::chart{...}` directive: canonical form, parsing, networks."""

from __future__ import annotations

import pytest

from pypsa_app.backend.schemas.charts import CHART_VARIANTS, StatisticsChart
from pypsa_app.backend.services.charts.definition import parse_definition, source_of
from pypsa_app.backend.services.charts.directive import (
    chart_directive,
    directive_networks,
    parse_chart_directives,
)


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
    }.get(source, {})
    definition = parse_definition(
        {"source": source, "query": query, "networks": ["a.record"]}
    )

    [parsed] = parse_chart_directives(chart_directive(definition))

    assert parsed.attrs["source"] == source
    assert parsed.attrs["form"] == definition.form
    assert list(parsed.attrs)[:3] == ["source", "form", "networks"]


def test_the_query_carries_only_what_was_set() -> None:
    definition = parse_definition(
        {"source": "sankey", "query": {"threshold": 0.05}, "networks": ["a.record"]}
    )

    [parsed] = parse_chart_directives(chart_directive(definition))

    assert parsed.attrs["query"] == '{"threshold":0.05}'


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
