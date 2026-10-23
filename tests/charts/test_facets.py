"""The facet compiler: one frame fanned out into panels on shared axes."""

from __future__ import annotations

import pandas as pd
import pytest

from pypsa_app.backend.schemas.charts import Encoding
from pypsa_app.backend.services.charts.compilers.bars import bar_layout, bars
from pypsa_app.backend.services.charts.compilers.facets import (
    MAX_PANELS,
    facet_panels,
)
from pypsa_app.backend.services.charts.compilers.lines import lines
from pypsa_app.backend.services.charts.spec import ChartRenderError


def _bar_frame(panels: list[str] | None = None) -> pd.DataFrame:
    rows = []
    for k, panel in enumerate(panels or ["a", "b", "c"]):
        for carrier, value in (("wind", 3.0 + k), ("solar", 7.0 * (k + 1))):
            rows.append({"panel": panel, "carrier": carrier, "value": value})
    return pd.DataFrame(rows)


def _enc(**kw: object) -> Encoding:
    return Encoding(facet="panel", **kw)  # type: ignore[arg-type]


def _value_axes(option: dict, key: str = "yAxis") -> list[dict]:
    return option[key]


def test_bars_share_categories_and_value_axis_bounds() -> None:
    frame = _bar_frame()
    out = facet_panels(frame, _enc(x="carrier"), "MW", "bar")
    opt = out.option
    assert len(opt["grid"]) == len(opt["series"]) == 3
    cats = [a["data"] for a in opt["xAxis"]]
    assert cats[0] == cats[1] == cats[2]
    mins = {a["min"] for a in opt["yAxis"]}
    maxs = {a["max"] for a in opt["yAxis"]}
    assert len(mins) == len(maxs) == 1
    assert mins == {0}
    assert maxs.pop() >= 21.0
    for i, s in enumerate(opt["series"]):
        assert s["xAxisIndex"] == s["yAxisIndex"] == i
        assert opt["xAxis"][i]["gridIndex"] == opt["yAxis"][i]["gridIndex"] == i


def test_stacked_extent_covers_the_largest_stack() -> None:
    rows = [
        {"panel": "a", "carrier": "x", "g": "p", "value": 6.0},
        {"panel": "a", "carrier": "x", "g": "q", "value": 6.0},
        {"panel": "a", "carrier": "x", "g": "r", "value": -4.0},
        {"panel": "b", "carrier": "x", "g": "p", "value": 1.0},
        {"panel": "b", "carrier": "x", "g": "q", "value": 20.0},
    ]
    enc = _enc(x="carrier", series="g")
    out = facet_panels(pd.DataFrame(rows), enc, "MW", "stacked_bar")
    axis = out.option["yAxis"][0]
    assert axis["max"] >= 21.0
    assert axis["min"] <= -4.0
    # the largest single bar is 20, so a plain max would stop short of 21
    assert axis["max"] > 20.0
    stacks = {s["stack"] for s in out.option["series"]}
    assert len(stacks) == 2  # one stack per panel


def test_axis_bounds_are_one_two_five_steps() -> None:
    frame = pd.DataFrame(
        [
            {"panel": "a", "carrier": "x", "value": 37.0},
            {"panel": "b", "carrier": "x", "value": 3.0},
        ]
    )
    out = facet_panels(frame, _enc(x="carrier"), None, "bar")
    axis = out.option["yAxis"][0]
    assert axis["min"] == 0
    assert axis["max"] == 40


def test_panels_follow_order() -> None:
    out = facet_panels(
        _bar_frame(), _enc(x="carrier"), "MW", "bar", order=["c", "a", "b"]
    )
    assert [t["text"] for t in out.option["title"]] == ["c", "a", "b"]


def test_default_order_is_first_seen() -> None:
    out = facet_panels(_bar_frame(["z", "a", "m"]), _enc(x="carrier"), "MW", "bar")
    assert [t["text"] for t in out.option["title"]] == ["z", "a", "m"]


def test_area_panels_share_time_bounds() -> None:
    rows = []
    for panel, stamps in (
        ("a", ["2030-01-01T00:00:00", "2030-01-01T02:00:00"]),
        ("b", ["2030-01-01T01:00:00", "2030-01-01T05:00:00"]),
    ):
        rows.extend(
            {"panel": panel, "snapshot": t, "g": g, "value": 1.0}
            for t in stamps
            for g in ("p", "q")
        )
    frame = pd.DataFrame(rows)
    frame["snapshot"] = pd.to_datetime(frame["snapshot"])
    enc = _enc(x="snapshot", series="g", time=True)
    out = facet_panels(frame, enc, "MW", "area")
    xs = out.option["xAxis"]
    assert {a["min"] for a in xs} == {"2030-01-01T00:00:00"}
    assert {a["max"] for a in xs} == {"2030-01-01T05:00:00"}
    assert all(a["type"] == "time" for a in xs)
    assert out.option["yAxis"][0]["min"] == 0


def test_period_panels_keep_their_own_time_range() -> None:
    rows = [
        {"period": p, "snapshot": f"{p}-01-01T0{h}:00:00", "g": "x", "value": 1.0}
        for p in (2030, 2040)
        for h in (0, 1)
    ]
    frame = pd.DataFrame(rows)
    frame["snapshot"] = pd.to_datetime(frame["snapshot"])
    enc = Encoding(x="snapshot", series="g", time=True, facet="period")
    out = facet_panels(frame, enc, "MW", "area")
    assert all("min" not in a for a in out.option["xAxis"])


def test_duration_curve_draws_one_line_per_series_per_panel() -> None:
    rows = [
        {"panel": p, "g": g, "value": float(v)}
        for p in ("a", "b")
        for g in ("p", "q", "r")
        for v in range(5)
    ]
    out = facet_panels(pd.DataFrame(rows), _enc(series="g"), "MW", "duration_curve")
    assert len(out.option["series"]) == 6
    assert {s["name"] for s in out.option["series"]} == {"p", "q", "r"}
    assert out.option["yAxis"][0]["max"] == out.option["yAxis"][1]["max"]


def test_one_legend_lists_each_series_once() -> None:
    rows = [
        {"panel": p, "carrier": "x", "g": g, "value": 1.0}
        for p, gs in (("a", ["p", "q"]), ("b", ["q", "r"]))
        for g in gs
    ]
    out = facet_panels(pd.DataFrame(rows), _enc(x="carrier", series="g"), None, "bar")
    assert out.option["legend"]["data"] == ["p", "q", "r"]


def test_no_series_dimension_means_no_legend() -> None:
    out = facet_panels(_bar_frame(), _enc(x="carrier"), "MW", "bar")
    assert "legend" not in out.option


def test_more_than_max_panels_is_refused() -> None:
    panels = [f"n{i}" for i in range(MAX_PANELS + 1)]
    with pytest.raises(ChartRenderError) as err:
        facet_panels(_bar_frame(panels), _enc(x="carrier"), "MW", "bar")
    assert str(err.value) == (
        "10 panels on 'panel' exceed the 9 a chart draws; filter panel to fewer values"
    )


def test_five_panels_form_three_columns_and_two_rows() -> None:
    out = facet_panels(
        _bar_frame([f"n{i}" for i in range(5)]), _enc(x="carrier"), "MW", "bar"
    )
    grids = out.option["grid"]
    assert all("bottom" not in g for g in grids)
    assert len({g["left"] for g in grids}) == 3
    assert len({g["top"] for g in grids}) == 2
    assert all(g["height"] == 200 for g in grids)
    assert out.height == 2 * (24 + 20 + 200 + 12) + 8


def test_column_counts() -> None:
    def cols(n: int) -> int:
        out = facet_panels(
            _bar_frame([f"n{i}" for i in range(n)]), _enc(x="carrier"), "MW", "bar"
        )
        return len({g["left"] for g in out.option["grid"]})

    assert [cols(n) for n in (1, 2, 3, 4, 6)] == [1, 2, 3, 2, 3]


def test_unit_names_only_the_first_column_axes() -> None:
    out = facet_panels(
        _bar_frame([f"n{i}" for i in range(5)]), _enc(x="carrier"), "MW", "bar"
    )
    names = [a["name"] for a in out.option["yAxis"]]
    assert names == ["MW", "", "", "MW", ""]


def test_horizontal_bars_name_the_unit_on_the_bottom_row() -> None:
    rows = [
        {"panel": p, "carrier": f"carrier-{i}", "value": float(i + 1)}
        for p in ("a", "b", "c", "d")
        for i in range(8)
    ]
    out = facet_panels(pd.DataFrame(rows), _enc(x="carrier"), "MW", "bar")
    assert [a["name"] for a in out.option["xAxis"]] == ["", "", "MW", "MW"]
    # biggest category first, the same on every panel
    cats = [a["data"] for a in out.option["yAxis"]]
    assert cats[0] == cats[3]
    assert cats[0][0] == "carrier-7"


def test_titles_carry_label_keys() -> None:
    out = facet_panels(_bar_frame(), _enc(x="carrier"), "MW", "bar")
    first = out.option["title"][0]
    assert first == {
        "text": "a",
        "labelKey": {"dimension": "panel", "value": "a"},
        "left": 8,
        "top": first["top"],
    }
    assert first["top"] == 0


def test_panel_category_labels_fit_the_panel() -> None:
    frame = pd.DataFrame(
        [
            {"panel": p, "carrier": f"carrier-{i}", "value": float(i + 1)}
            for p in ("a", "b", "c")
            for i in range(5)
        ]
    )
    out = facet_panels(frame, _enc(x="carrier"), "MW", "bar")
    for axis in out.option["xAxis"]:
        assert axis["axisLabel"] == {
            "interval": 0,
            "width": 50,
            "overflow": "truncate",
            "rotate": 30,
        }


def test_few_panel_categories_stay_flat() -> None:
    for panels in (["a", "b"], ["a", "b", "c"]):
        out = facet_panels(_bar_frame(panels), _enc(x="carrier"), "MW", "bar")
        for axis in out.option["xAxis"]:
            label = axis["axisLabel"]
            assert "rotate" not in label
            assert label["overflow"] == "break"
            assert label["width"] >= 48


def test_first_column_keeps_an_inset() -> None:
    out = facet_panels(_bar_frame(["a", "b", "c"]), _enc(x="carrier"), "MW", "bar")
    assert [g["left"] for g in out.option["grid"]] == [8, "33.3333%", "66.6667%"]


def test_horizontal_panel_labels_are_capped() -> None:
    rows = [
        {"panel": p, "carrier": f"a-long-carrier-name-{i}", "value": float(i + 1)}
        for p in ("a", "b", "c")
        for i in range(8)
    ]
    out = facet_panels(pd.DataFrame(rows), _enc(x="carrier"), "MW", "bar")
    for axis in out.option["yAxis"]:
        assert axis["axisLabel"]["width"] == 50
        assert axis["axisLabel"]["overflow"] == "truncate"
        assert axis["axisLabel"]["hideOverlap"] is True
        assert "interval" not in axis["axisLabel"]


def test_shared_value_axes_tick_on_the_nice_step() -> None:
    frame = pd.DataFrame(
        [
            {"panel": p, "carrier": c, "value": v}
            for p, c, v in (("a", "x", -5.0), ("b", "x", 10.0))
        ]
    )
    out = facet_panels(frame, _enc(x="carrier"), "MW", "line")
    for axis in out.option["yAxis"]:
        assert (axis["min"], axis["max"], axis["interval"]) == (-5.0, 10.0, 5.0)


def test_value_axis_labels_hide_overlap() -> None:
    for form in ("bar", "line", "duration_curve"):
        out = facet_panels(_bar_frame(), _enc(x="carrier"), "MW", form)
        for key in ("xAxis", "yAxis"):
            for axis in out.option[key]:
                if axis["type"] == "value":
                    assert axis["axisLabel"]["hideOverlap"] is True


def test_a_constant_value_keeps_a_span_on_the_shared_axis() -> None:
    frame = pd.DataFrame(
        [{"panel": p, "carrier": "x", "value": 5.0} for p in ("a", "b")]
    )
    out = facet_panels(frame, _enc(x="carrier"), None, "line")
    for axis in out.option["yAxis"]:
        assert axis["min"] < axis["max"]


def test_time_axes_keep_their_labels_in_panels() -> None:
    frame = pd.DataFrame(
        {
            "panel": ["a", "a", "b", "b"],
            "snapshot": pd.to_datetime(["2030-01-01", "2030-01-02"] * 2),
            "value": [1.0, 2.0, 3.0, 4.0],
        }
    )
    enc = _enc(x="snapshot", time=True)
    out = facet_panels(frame, enc, "MW", "line")
    assert all("rotate" not in a.get("axisLabel", {}) for a in out.option["xAxis"])


def test_unfaceted_output_is_unchanged() -> None:
    frame = _bar_frame(["a"]).drop(columns="panel")
    enc = Encoding(x="carrier")
    plain = bars(frame, enc, "MW", stacked=False)
    assert bars(frame, enc, "MW", stacked=False, categories=None) == plain
    categories, horizontal = bar_layout(frame, enc)
    assert categories == ["wind", "solar"]
    assert horizontal is False
    assert "min" not in plain.option["yAxis"]
    assert "gridIndex" not in plain.option["yAxis"]
    line = lines(frame, enc, "MW", area=False)
    assert lines(frame, enc, "MW", area=False, categories=None) == line


def test_bars_given_categories_keep_their_order() -> None:
    frame = _bar_frame(["a"]).drop(columns="panel")
    out = bars(
        frame,
        Encoding(x="carrier"),
        "MW",
        stacked=False,
        categories=["solar", "wind"],
    )
    assert out.option["xAxis"]["data"] == ["solar", "wind"]
