"""`style.lines` become reference lines after the cache, never inside it."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.schemas.charts import (
    ChartPayload,
    GraphData,
    ReferenceLine,
    StatisticsChart,
    TableData,
)
from pypsa_app.backend.services.charts import cache
from pypsa_app.backend.services.charts.bind import Bound
from pypsa_app.backend.services.charts.cache import cached_payload
from pypsa_app.backend.services.charts.render import (
    cache_dump,
    render_cached,
    with_style_lines,
)
from tests.support.memo_cache import MemoCache, installed_memo_cache

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def memo() -> Iterator[MemoCache]:
    cache.lru.current()._store.clear()
    with installed_memo_cache() as memo:
        yield memo


def _definition(**extra: object) -> StatisticsChart:
    return StatisticsChart.model_validate(
        {
            "source": "statistics",
            "form": "bar",
            "query": {"metric": "optimal_capacity"},
            "networks": ["results/a.record"],
            **extra,
        }
    )


def _payload() -> ChartPayload:
    data = TableData(
        columns=["x", "v"],
        rows=[["a", 1.0]],
        encoding={"x": "x", "reference_lines": [{"value": 1.0}]},
    )
    return ChartPayload(data=data)


def _lines(payload: ChartPayload) -> list[ReferenceLine]:
    assert isinstance(payload.data, TableData)
    return payload.data.encoding.reference_lines


def test_y_and_x_lines_get_their_orientation_and_label() -> None:
    definition = _definition(
        style={
            "lines": [
                {"value": 5, "axis": "y", "label": "cap"},
                {"value": "2030", "axis": "x"},
            ]
        }
    )

    out = with_style_lines(_payload(), definition)

    assert [(r.value, r.orientation, r.label, r.axis) for r in _lines(out)] == [
        (1.0, "horizontal", None, "primary"),
        (5.0, "horizontal", "cap", "primary"),
        ("2030", "vertical", None, "primary"),
    ]


def test_the_input_payload_is_not_mutated() -> None:
    payload = _payload()
    with_style_lines(payload, _definition(style={"lines": [{"value": 5}]}))

    assert len(_lines(payload)) == 1


def test_without_lines_the_payload_is_returned_as_is() -> None:
    payload = _payload()

    assert with_style_lines(payload, _definition()) is payload


def test_other_data_kinds_are_untouched() -> None:
    payload = ChartPayload(data=GraphData(nodes=[], edges=[]))

    out = with_style_lines(payload, _definition(style={"lines": [{"value": 5}]}))

    assert out.data == payload.data


def test_styles_differing_definitions_share_one_cache_entry() -> None:
    calls: list[int] = []

    def compute() -> ChartPayload:
        calls.append(1)
        return _payload()

    bound = Bound(binds="records", paths=("results/a.record",), version="v1")
    plain = _definition()
    styled = _definition(style={"lines": [{"value": 5}]}, echarts={"grid": {"top": 40}})

    assert cache_dump(plain) == cache_dump(styled)
    # seed the entry; a miss below would render the unreadable record and raise
    first = cached_payload(cache_dump(plain), bound.version, compute)
    second = render_cached(styled, bound)

    assert len(calls) == 1
    assert len(_lines(first)) == 1
    assert len(_lines(second)) == 2
    # the cached object stays unstyled
    assert len(_lines(render_cached(plain, bound))) == 1
