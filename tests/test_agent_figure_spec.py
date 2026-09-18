"""figure_spec: the pure validator for the assistant's figure.json artifact.

One case per rule in the artifact contract (.docs/assistant-chart-figures/spec.md),
plus the multiple-findings and render_findings behaviors. `validate_figure` never
stops at the first finding, so most cases assert a specific finding is present in
an otherwise-minimal artifact rather than that it is the only one.
"""

import json
from typing import Any

import pytest

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.agent.figure_spec import (
    SERIES_TYPES,
    FigureSpecError,
    Finding,
    render_findings,
    validate_figure,
)

MAX_BYTES = 10 * 1024 * 1024


def _minimal_option() -> dict[str, Any]:
    return {
        "dataset": [{"id": "ldc"}],
        "xAxis": {"type": "value"},
        "yAxis": {"type": "value"},
        "series": [
            {"type": "line", "datasetId": "ldc", "encode": {"x": "hour", "y": "v"}}
        ],
        "tooltip": {"trigger": "axis", "formatter": "{b}: {c} GW"},
    }


def _minimal_datasets() -> dict[str, Any]:
    return {"ldc": {"columns": ["hour", "v"], "rows": [[1, 98.2], [2, 97.9]]}}


def _figure(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "version": 1,
        "option": _minimal_option(),
        "datasets": _minimal_datasets(),
    }
    payload.update(overrides)
    return payload


def _encode(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload).encode()


def _findings(payload: dict[str, Any], max_bytes: int = MAX_BYTES) -> list[Finding]:
    with pytest.raises(FigureSpecError) as exc_info:
        validate_figure(_encode(payload), max_bytes=max_bytes)
    return exc_info.value.findings


def _by_path(findings: list[Finding], path: str) -> Finding:
    matches = [f for f in findings if f.path == path]
    assert matches, f"no finding at {path!r}, got {[f.path for f in findings]}"
    return matches[0]


def test_minimal_valid_artifact_passes() -> None:
    spec = validate_figure(_encode(_figure()), max_bytes=MAX_BYTES)
    assert spec.option["series"][0]["type"] == "line"
    assert spec.datasets["ldc"].columns == ["hour", "v"]
    assert spec.datasets["ldc"].rows == [[1, 98.2], [2, 97.9]]


def test_figure_spec_error_is_domain_error_with_422() -> None:
    with pytest.raises(FigureSpecError) as exc_info:
        validate_figure(b"not json", max_bytes=MAX_BYTES)
    err = exc_info.value
    assert isinstance(err, DomainError)
    assert err.status_code == 422
    assert err.detail == f"figure.json rejected: {len(err.findings)} findings"


def test_rejects_invalid_json() -> None:
    findings = []
    with pytest.raises(FigureSpecError) as exc_info:
        validate_figure(b"{not valid json", max_bytes=MAX_BYTES)
    findings = exc_info.value.findings
    assert len(findings) == 1
    assert findings[0].path == ""


def test_rejects_non_object_root() -> None:
    with pytest.raises(FigureSpecError) as exc_info:
        validate_figure(b"[1, 2, 3]", max_bytes=MAX_BYTES)
    findings = exc_info.value.findings
    assert _by_path(findings, "").message


def test_rejects_version_not_1() -> None:
    findings = _findings(_figure(version=2))
    assert _by_path(findings, "version")


def test_rejects_missing_version() -> None:
    payload = _figure()
    del payload["version"]
    findings = _findings(payload)
    assert _by_path(findings, "version")


def test_rejects_option_not_object() -> None:
    findings = _findings(_figure(option="not an object"))
    assert _by_path(findings, "option")


def test_rejects_datasets_not_object() -> None:
    findings = _findings(_figure(datasets=["not", "a", "dict"]))
    assert _by_path(findings, "datasets")


def test_rejects_string_at_function_only_path() -> None:
    option = _minimal_option()
    option["tooltip"]["valueFormatter"] = "{value} GW"
    findings = _findings(_figure(option=option))
    finding = _by_path(findings, "option.tooltip.valueFormatter")
    assert "formatter" in finding.fix


def test_function_only_path_strips_base_option_prefix() -> None:
    option = _minimal_option()
    option["baseOption"] = {"tooltip": {"valueFormatter": "{value} GW"}}
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.baseOption.tooltip.valueFormatter")


def test_function_only_path_ignores_non_string_value() -> None:
    # A dict (the JSON encoding closest to "not a plain string") at a
    # function-only path is not flagged -- only a *string* triggers the rule,
    # since that's the observed failure class (a template written where a
    # function is required).
    option = _minimal_option()
    option["series"][0]["renderItem"] = {"not": "a string"}
    spec = validate_figure(_encode(_figure(option=option)), max_bytes=MAX_BYTES)
    assert spec.option["series"][0]["renderItem"] == {"not": "a string"}


def test_rejects_less_than_in_formatter() -> None:
    option = _minimal_option()
    option["tooltip"]["formatter"] = "<b>{b}</b>: {c}"
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.tooltip.formatter")


def test_allows_formatter_without_less_than() -> None:
    spec = validate_figure(_encode(_figure()), max_bytes=MAX_BYTES)
    assert spec.option["tooltip"]["formatter"] == "{b}: {c} GW"


@pytest.mark.parametrize(
    "key",
    ["link", "sublink"],
)
def test_rejects_blocked_title_keys(key: str) -> None:
    option = _minimal_option()
    option["title"] = {"text": "Chart", key: "https://example.com"}
    findings = _findings(_figure(option=option))
    assert _by_path(findings, f"option.title.{key}")


def test_rejects_blocked_toolbox_key() -> None:
    option = _minimal_option()
    option["toolbox"] = {"show": True}
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.toolbox")


def test_rejects_blocked_graphic_key() -> None:
    option = _minimal_option()
    option["graphic"] = {"type": "text"}
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.graphic")


def test_rejects_blocked_dataset_transform_array_form() -> None:
    option = _minimal_option()
    option["dataset"] = [{"id": "ldc"}, {"transform": {"type": "sort"}}]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.dataset[1].transform")


def test_rejects_blocked_dataset_transform_object_form() -> None:
    option = _minimal_option()
    option["dataset"] = {"id": "ldc", "transform": {"type": "sort"}}
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.dataset.transform")


def test_rejects_image_url_string() -> None:
    option = _minimal_option()
    option["series"][0]["symbol"] = "image://https://example.com/x.png"
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.series[0].symbol")


def test_rejects_background_color() -> None:
    option = _minimal_option()
    option["backgroundColor"] = "#fff"
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.backgroundColor")


def test_rejects_background_color_nested() -> None:
    option = _minimal_option()
    option["title"] = {"textStyle": {"backgroundColor": "#fff"}}
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.title.textStyle.backgroundColor")


def test_rejects_series_missing_type() -> None:
    option = _minimal_option()
    del option["series"][0]["type"]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.series[0].type")


def test_rejects_series_unknown_type() -> None:
    option = _minimal_option()
    option["series"][0]["type"] = "not-a-real-type"
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.series[0].type")


def test_rejects_series_count_over_50() -> None:
    option = _minimal_option()
    option["series"] = [
        {"type": "line", "datasetId": "ldc", "encode": {"x": "hour", "y": "v"}}
        for _ in range(51)
    ]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.series")


def test_allows_series_count_at_50() -> None:
    option = _minimal_option()
    option["series"] = [
        {"type": "line", "datasetId": "ldc", "encode": {"x": "hour", "y": "v"}}
        for _ in range(50)
    ]
    spec = validate_figure(_encode(_figure(option=option)), max_bytes=MAX_BYTES)
    assert len(spec.option["series"]) == 50


def test_rejects_dataset_entry_id_without_source_missing_from_datasets() -> None:
    option = _minimal_option()
    option["dataset"] = [{"id": "unknown-id"}]
    del option["series"][0]["datasetId"]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.dataset[0].id")


def test_dataset_entry_with_source_does_not_require_datasets_entry() -> None:
    option = _minimal_option()
    option["dataset"] = [{"source": [["hour", "v"], [1, 2]]}]
    del option["series"][0]["datasetId"]
    option["series"][0]["type"] = "line"
    spec = validate_figure(_encode(_figure(option=option)), max_bytes=MAX_BYTES)
    assert spec.option["dataset"] == [{"source": [["hour", "v"], [1, 2]]}]


def test_rejects_unresolved_series_dataset_id() -> None:
    option = _minimal_option()
    option["series"][0]["datasetId"] = "does-not-exist"
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.series[0].datasetId")


def test_datasets_map_key_alone_does_not_resolve_a_series_dataset_id() -> None:
    # A `datasets` map entry alone no longer satisfies a series' datasetId --
    # bindFigure (the client) only fills dataset entries that already exist
    # under option.dataset, so a datasetId with no matching option.dataset
    # entry would bind to nothing and render an empty chart even though the
    # row data is present in datasets.
    option = _minimal_option()
    option["dataset"] = [{"id": "other"}]
    option["series"][0]["datasetId"] = "ldc"
    payload = _figure(
        option=option,
        datasets={"other": {"columns": ["a"], "rows": [[1]]}, **_minimal_datasets()},
    )
    findings = _findings(payload)
    finding = _by_path(findings, "option.series[0].datasetId")
    assert "ldc" in finding.message
    assert "option.dataset" in finding.fix


def test_dataset_id_under_base_option_resolves_for_series_under_options_array() -> None:
    # ECharts merges options[] onto baseOption at runtime, so a series under
    # one option root may legitimately reference a dataset id declared under
    # a *different* root -- valid_ids must be the union across every root,
    # not just the root the series happens to live in.
    option = {
        "baseOption": {"dataset": [{"id": "ldc", "source": [["hour", "v"], [1, 2]]}]},
        "xAxis": {"type": "value"},
        "yAxis": {"type": "value"},
        "options": [{"series": [{"type": "line", "datasetId": "ldc"}]}],
    }
    spec = validate_figure(
        _encode(_figure(option=option, datasets={})), max_bytes=MAX_BYTES
    )
    assert spec.option["options"][0]["series"][0]["datasetId"] == "ldc"


def test_rejects_nested_root_dataset_entry_without_inline_source() -> None:
    # bindFigure (the client) only fills option.dataset entries from the
    # `datasets` map at the *top-level* option root -- a source-less entry
    # under baseOption/options[]/media[].option relies on the same map but
    # never gets filled, so it must carry its own inline source instead. This
    # holds even when the id happens to match a `datasets` map key, which is
    # what let this slip through validation before: "ldc" is a valid
    # top-level dataset id, but the entry lives under baseOption.
    option = _minimal_option()
    del option["series"][0]["datasetId"]
    option["baseOption"] = {
        "dataset": [{"id": "ldc"}],
        "series": [{"type": "line", "datasetId": "ldc"}],
    }
    findings = _findings(_figure(option=option))
    finding = _by_path(findings, "option.baseOption.dataset[0].id")
    assert "inline source" in finding.message


def test_nested_root_dataset_entry_with_inline_source_is_fine() -> None:
    option = _minimal_option()
    del option["series"][0]["datasetId"]
    option["baseOption"] = {
        "dataset": [{"id": "ldc", "source": [["hour", "v"], [1, 2]]}],
        "series": [{"type": "line", "datasetId": "ldc"}],
    }
    spec = validate_figure(_encode(_figure(option=option)), max_bytes=MAX_BYTES)
    assert spec.option["baseOption"]["dataset"][0]["source"] == [["hour", "v"], [1, 2]]


def test_rejects_dataset_rows_not_matching_columns_length() -> None:
    payload = _figure(
        datasets={"ldc": {"columns": ["hour", "v"], "rows": [[1, 2], [1, 2, 3]]}}
    )
    findings = _findings(payload)
    assert _by_path(findings, "datasets.ldc.rows[1]")


def test_rejects_total_cells_over_200000() -> None:
    columns = ["a", "b"]
    rows = [[i, i] for i in range(100_001)]  # 200_002 cells
    payload = _figure(datasets={"ldc": {"columns": columns, "rows": rows}})
    findings = _findings(payload)
    assert _by_path(findings, "datasets")


def test_rejects_option_over_256kb() -> None:
    option = _minimal_option()
    option["series"][0]["data"] = ["x" * 1000 for _ in range(300)]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option")


def test_rejects_input_over_max_bytes() -> None:
    payload = _encode(_figure())
    with pytest.raises(FigureSpecError) as exc_info:
        validate_figure(payload, max_bytes=len(payload) - 1)
    assert _by_path(exc_info.value.findings, "")


def test_multiple_findings_are_all_reported() -> None:
    option = _minimal_option()
    option["toolbox"] = {"show": True}
    option["backgroundColor"] = "#fff"
    del option["series"][0]["type"]
    findings = _findings(_figure(option=option, version=2))
    paths = {f.path for f in findings}
    assert paths == {
        "version",
        "option.toolbox",
        "option.backgroundColor",
        "option.series[0].type",
    }


def test_render_findings_one_line_per_finding() -> None:
    findings = [
        Finding(
            path="option.toolbox",
            message="toolbox is not allowed",
            fix="remove toolbox",
        ),
        Finding(path="version", message="version must be 1", fix="set version to 1"),
    ]
    rendered = render_findings(findings)
    lines = rendered.splitlines()
    assert lines == [
        "option.toolbox: toolbox is not allowed. remove toolbox",
        "version: version must be 1. set version to 1",
    ]


def test_rejects_blocked_title_array_form() -> None:
    option = _minimal_option()
    option["title"] = [{"text": "a", "link": "https://evil.example"}]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.title[0].link")


def test_media_option_is_checked_for_blocked_keys() -> None:
    # `option.media[].option` (ECharts media-query form) nests a third full
    # option root, alongside baseOption and options[] -- every path-matched
    # check must reach into it too.
    option = _minimal_option()
    option["media"] = [
        {
            "query": {"maxWidth": 400},
            "option": {"toolbox": {"show": True}, "graphic": {"type": "text"}},
        }
    ]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.media[0].option.toolbox")
    assert _by_path(findings, "option.media[0].option.graphic")


def test_function_only_path_strips_media_option_prefix() -> None:
    option = _minimal_option()
    option["media"] = [
        {"query": {}, "option": {"tooltip": {"valueFormatter": "{value}"}}}
    ]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.media[0].option.tooltip.valueFormatter")


def test_series_checks_apply_under_base_option() -> None:
    option = _minimal_option()
    option["baseOption"] = {"series": [{"type": "not-real"} for _ in range(60)]}
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.baseOption.series")
    assert _by_path(findings, "option.baseOption.series[0].type")


def test_series_checks_apply_under_options_array() -> None:
    option = _minimal_option()
    option["options"] = [{"series": {"type": "nope", "datasetId": "missing"}}]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.options[0].series.type")
    assert _by_path(findings, "option.options[0].series.datasetId")


def test_flags_non_dict_options_array_entry() -> None:
    option = _minimal_option()
    option["options"] = [{"series": []}, "not-a-dict"]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.options[1]")


def test_flags_non_dict_media_option_value() -> None:
    option = _minimal_option()
    option["media"] = [{"query": {"maxWidth": 400}, "option": "not-a-dict"}]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.media[0].option")


def test_flags_media_entry_missing_option_key() -> None:
    option = _minimal_option()
    option["media"] = [{"query": {"maxWidth": 400}}]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.media[0].option")


def test_dataset_id_resolution_applies_under_media_option() -> None:
    option = _minimal_option()
    option["media"] = [
        {"query": {"maxWidth": 500}, "option": {"dataset": [{"id": "missing-id"}]}}
    ]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.media[0].option.dataset[0].id")


def test_series_as_single_object_is_checked() -> None:
    option = _minimal_option()
    option["series"] = {"type": "fake-type", "datasetId": "nope"}
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.series.type")
    assert _by_path(findings, "option.series.datasetId")


def test_series_list_flags_non_dict_entries() -> None:
    option = _minimal_option()
    option["series"] = ["line", None, 5]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.series[0]")
    assert _by_path(findings, "option.series[1]")
    assert _by_path(findings, "option.series[2]")


def test_rejects_deeply_nested_json_without_crashing() -> None:
    # A ~100k-level nested empty-array chain is syntactically valid JSON, but
    # both CPython's decoder and a naive recursive walker blow their stack on
    # it. validate_figure must turn that into a finding, not a 500.
    payload = b"[" * 100_000 + b"]" * 100_000
    with pytest.raises(FigureSpecError) as exc_info:
        validate_figure(payload, max_bytes=MAX_BYTES)
    findings = exc_info.value.findings
    assert findings
    assert findings[0].path == ""


def test_walker_depth_cap_does_not_crash_and_is_a_finding() -> None:
    deep: dict[str, Any] = {}
    node = deep
    for _ in range(2000):
        node["nested"] = {}
        node = node["nested"]
    option = _minimal_option()
    option["deep"] = deep
    findings = _findings(_figure(option=option))
    assert any(
        "depth" in f.message.lower() or "nest" in f.message.lower() for f in findings
    )


def test_max_bytes_fails_fast_without_parsing() -> None:
    payload = b"not json at all, but also over the byte cap"
    with pytest.raises(FigureSpecError) as exc_info:
        validate_figure(payload, max_bytes=5)
    findings = exc_info.value.findings
    assert len(findings) == 1
    assert findings[0].path == ""
    assert "byte" in findings[0].message


def test_dataset_row_mismatch_findings_are_capped_per_dataset() -> None:
    rows = [[1, 2, 3]] * 10
    payload = _figure(datasets={"ldc": {"columns": ["a", "b"], "rows": rows}})
    findings = _findings(payload)
    mismatch_findings = [f for f in findings if f.path.startswith("datasets.ldc.rows")]
    assert len(mismatch_findings) == 2
    assert mismatch_findings[0].path == "datasets.ldc.rows[0]"
    assert mismatch_findings[1].path == "datasets.ldc.rows"
    assert "9" in mismatch_findings[1].message


def test_flags_non_dict_dataset_entry() -> None:
    option = _minimal_option()
    option["dataset"] = [{"id": "ldc"}, "not-a-dict"]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.dataset[1]")


def test_flags_non_string_dataset_id() -> None:
    option = _minimal_option()
    option["dataset"] = [{"id": 7}]
    del option["series"][0]["datasetId"]
    findings = _findings(_figure(option=option))
    assert _by_path(findings, "option.dataset[0].id")


def test_rejects_version_as_bool_true() -> None:
    # bool is an int subclass in Python -- `True == 1` -- so an isinstance
    # guard is needed to keep it out.
    findings = _findings(_figure(version=True))
    assert _by_path(findings, "version")


def test_rejects_version_as_float() -> None:
    findings = _findings(_figure(version=1.0))
    assert _by_path(findings, "version")


def test_series_types_cover_expected_names() -> None:
    expected = {
        "line",
        "bar",
        "pie",
        "scatter",
        "effectScatter",
        "radar",
        "tree",
        "treemap",
        "sunburst",
        "boxplot",
        "candlestick",
        "heatmap",
        "map",
        "parallel",
        "lines",
        "graph",
        "sankey",
        "funnel",
        "gauge",
        "pictorialBar",
        "themeRiver",
        "custom",
    }
    assert expected <= SERIES_TYPES


# --- height and maps ---------------------------------------------------------


def _regions() -> dict[str, Any]:
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"name": "DE"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[6, 47], [15, 47], [15, 55], [6, 55], [6, 47]]],
                },
            }
        ],
    }


def test_height_is_read_and_defaulted() -> None:
    assert validate_figure(_encode(_figure()), max_bytes=MAX_BYTES).height == 360
    assert (
        validate_figure(_encode(_figure(height=480)), max_bytes=MAX_BYTES).height == 480
    )


@pytest.mark.parametrize("height", [100, 961, 300.0, True, "360"])
def test_rejects_a_height_out_of_range_or_of_the_wrong_type(height: Any) -> None:
    findings = _findings(_figure(height=height))
    assert "240 and 960" in _by_path(findings, "height").message


def test_maps_are_returned_and_a_map_series_must_name_one() -> None:
    option = {
        "geo": {"map": "study"},
        "series": [{"type": "map", "map": "study", "geoIndex": 0, "data": []}],
    }
    spec = validate_figure(
        _encode(
            {
                "version": 1,
                "option": option,
                "datasets": {},
                "maps": {"study": _regions()},
            }
        ),
        max_bytes=MAX_BYTES,
    )
    assert set(spec.maps) == {"study"}

    findings = _findings({"version": 1, "option": option, "datasets": {}})
    assert (
        "not one of the figure's maps" in _by_path(findings, "option.geo.map").message
    )
    assert _by_path(findings, "option.series[0].map")


def test_a_geo_series_needs_a_geo_component() -> None:
    option = {
        "series": [
            {"type": "pie", "coordinateSystem": "geo", "center": [10, 50], "data": []}
        ]
    }
    findings = _findings({"version": 1, "option": option, "datasets": {}})
    assert _by_path(findings, "option.series[0].coordinateSystem")


def test_rejects_a_map_that_is_not_polygons_with_names() -> None:
    bad = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {},
                "geometry": {"type": "Point", "coordinates": [1, 2]},
            },
            {
                "type": "Feature",
                "properties": {"name": 3},
                "geometry": {"type": "Polygon", "coordinates": []},
            },
        ],
    }
    findings = _findings(
        {"version": 1, "option": {}, "datasets": {}, "maps": {"m": bad, "n": []}}
    )
    assert _by_path(findings, "maps.m.features[0]")
    assert _by_path(findings, "maps.m.features[1].properties.name")
    assert _by_path(findings, "maps.n")


def test_rejects_maps_over_the_point_cap() -> None:
    ring = [[i * 0.001, 0.0] for i in range(300_001)]
    huge = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"name": "x"},
                "geometry": {"type": "Polygon", "coordinates": [ring]},
            }
        ],
    }
    findings = _findings(
        {"version": 1, "option": {}, "datasets": {}, "maps": {"m": huge}},
        max_bytes=64 << 20,
    )
    assert "coordinate pairs" in _by_path(findings, "maps").message
