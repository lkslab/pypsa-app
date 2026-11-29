"""Tests for figure digests."""

from __future__ import annotations

from testbench.evals.evidence import figure_digest


def test_figure_digest_reads_series_points_ranges_and_axes() -> None:
    figure = {
        "version": 1,
        "option": {
            "xAxis": {"name": "hour"},
            "yAxis": [{"name": "MW"}],
            "series": [
                {"name": "solar", "type": "bar", "data": [0, 2.5, {"value": 7}]},
                {"name": "wind", "type": "line", "data": [[0, 1], [1, 3]]},
            ],
        },
        "datasets": [],
        "height": 300,
    }
    digest = figure_digest(figure)
    assert [s.name for s in digest.series] == ["solar", "wind"]
    assert digest.series[0].points == 3
    assert digest.series[0].min == 0
    assert digest.series[0].max == 7
    assert digest.series[1].max == 3
    assert digest.points == 5
    assert digest.empty is False
    assert digest.x_axis == "hour"
    assert digest.y_axis == "MW"


def test_figure_digest_flags_an_empty_chart() -> None:
    digest = figure_digest({"option": {"series": [{"name": "x", "data": []}]}})
    assert digest.empty is True
    assert digest.points == 0
    assert figure_digest({}).empty is True


def test_figure_digest_reads_the_apps_dataset_tables_through_encode() -> None:
    figure = {
        "option": {
            "dataset": [{"id": "curve0"}, {"id": "point0"}],
            "series": [
                {
                    "type": "line",
                    "name": "running cost",
                    "datasetId": "curve0",
                    "encode": {"x": "x", "y": "price"},
                },
                {
                    "type": "scatter",
                    "name": "clearing",
                    "datasetId": "point0",
                    "encode": {"x": "x", "y": "y"},
                },
            ],
        },
        "datasets": {
            "curve0": {
                "columns": ["x", "price"],
                "rows": [[0, 10], [2000, 25], [5000, 55]],
            },
            "point0": {"columns": ["x", "y"], "rows": [[4000, 55]]},
        },
    }
    digest = figure_digest(figure)
    assert digest.empty is False
    assert digest.points == 4
    assert digest.series[0].points == 3
    assert digest.series[0].min == 10
    assert digest.series[0].max == 55
    assert digest.series[1].max == 55


def test_figure_digest_reads_an_echarts_source_list_with_a_header_row() -> None:
    figure = {
        "option": {"series": {"type": "bar", "encode": {"x": "k", "y": "v"}}},
        "datasets": [{"source": [["k", "v"], [1, 2], [3, 4]]}],
    }
    digest = figure_digest(figure)
    assert digest.empty is False
    assert digest.series[0].points == 2
    assert digest.series[0].max == 4
