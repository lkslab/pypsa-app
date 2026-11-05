"""The statistics source: encoding, compilers, its six forms and the registry."""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING, Any, get_args

import numpy as np
import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.kernel.record import convert_to_record, write_network_record
from pypsa_app.backend.schemas.charts import DurationMarks, Encoding
from pypsa_app.backend.services.charts.compilers.duration import (
    _mark_line,
    detail,
    duration,
)
from pypsa_app.backend.services.charts.compilers.heatmap import heatmap
from pypsa_app.backend.services.charts.compilers.lines import lines
from pypsa_app.backend.services.charts.definition import FORMS, StatisticsForm
from pypsa_app.backend.services.charts.encoding import (
    MAX_SERIES,
    assign_encoding,
)
from pypsa_app.backend.services.charts.registry import SOURCES, source_infos
from pypsa_app.backend.services.charts.sources.statistics import (
    ASSUMED_NOTE,
    ASSUMED_UNIT,
    _unit_text,
    _wanted,
    flow_unit,
)
from pypsa_app.backend.services.charts.spec import ENGINE_SALT, ChartRenderError
from recordstats.query import StatisticsFrame, StatisticsQuery
from tests.charts.helpers import render_spec
from tests.helpers.networks import solved

if TYPE_CHECKING:
    from pathlib import Path

    from tests.statistics.fixtures import FixtureStore


NO_TIME = 'needs a time axis: set groupby_time="none" or a step'
BALANCE: dict[str, Any] = {
    "metric": "energy_balance",
    "groupby": ["carrier"],
    "filters": {"bus_carrier": "AC"},
    "groupby_time": "none",
}


def render(store: FixtureStore, fixture: str, params: dict[str, Any]) -> dict[str, Any]:
    """Render `params`, whose `kind` entry (if any) names the form."""
    query = {k: v for k, v in params.items() if k != "kind"}
    return render_form(store, fixture, params.get("kind"), query)


def render_form(
    store: FixtureStore, fixture: str, form: str | None, query: dict[str, Any]
) -> dict[str, Any]:
    f = store.get(fixture)
    return render_spec("statistics", query, f.records, f.networks, form).model_dump()


def synthetic(
    frame: pd.DataFrame, **query: Any
) -> tuple[StatisticsFrame, StatisticsQuery]:
    dims = tuple(c for c in frame.columns if c != "value")
    metric = query.pop("metric", "installed_capacity")
    return (
        StatisticsFrame(frame=frame, unit="MW", dimensions=dims),
        StatisticsQuery(metric=metric, networks=["n"], **query),
    )


def _stamped(
    store: FixtureStore, fixture: str, tmp_path: Path, currency: str | None
) -> Path:
    """The fixture's first network as a record the app converted, stamped
    with `currency` (None: converted before stamps carried one)."""
    member = store.get(fixture).members[0]
    source = tmp_path / f"{member.id}.nc"
    member.network.export_to_netcdf(source)
    dest = tmp_path / f"{member.id}.record"
    convert_to_record(
        source,
        dest,
        staging_root=tmp_path / "staging",
        origin="converted",
        source_path=source.name,
        run_id=None,
        display_name=source.name,
        replace=False,
        currency=currency,
    )
    return dest


COST = {"metric": "system_cost", "groupby": ["carrier"]}


def test_a_stamped_records_costs_read_in_its_currency(
    stats_fixtures: FixtureStore, tmp_path: Path
) -> None:
    record = _stamped(stats_fixtures, "ac_dc_meshed", tmp_path, "EUR")
    spec = render_spec("statistics", COST, [record], ["n"], "bar").model_dump()
    assert spec["unit"] == "EUR"
    assert spec["option"]["yAxis"]["name"] == "EUR"
    prices = {"metric": "prices", "groupby": ["name"], "groupby_time": "mean"}
    spec = render_spec("statistics", prices, [record], ["n"], "bar").model_dump()
    assert spec["unit"] == "EUR / MWh"


def test_an_unstamped_record_keeps_pypsas_placeholder(
    stats_fixtures: FixtureStore, tmp_path: Path
) -> None:
    f = stats_fixtures.get("ac_dc_meshed")
    spec = render_spec("statistics", COST, f.records, f.networks, "bar").model_dump()
    assert spec["unit"] == "currency"
    older = _stamped(stats_fixtures, "ac_dc_meshed", tmp_path, None)
    spec = render_spec("statistics", COST, [older], ["n"], "bar").model_dump()
    assert spec["unit"] == "currency"


def test_capacity_bar_has_carrier_on_x_and_no_series(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"},
    )
    assert spec["encoding"] == {"x": "carrier", "series": None, "time": False}
    (series,) = spec["option"]["series"]
    assert series["type"] == "bar"
    assert all(d["colorKey"]["dimension"] == "carrier" for d in series["data"])
    assert all(d["name"] == d["colorKey"]["value"] for d in series["data"])
    assert spec["unit"] == "MW"
    assert "gas" in spec["carriers"]
    assert "color" not in str(spec["option"]).lower().replace("colorkey", "").replace(
        "colorby", ""
    )


def test_two_network_comparison_gives_network_series(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    spec = render(
        stats_fixtures,
        "comparison",
        {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"},
    )
    assert spec["encoding"]["series"] == "network"
    keys = {s["colorKey"]["value"] for s in spec["option"]["series"]}
    assert keys == set(f.networks)
    assert {s["name"] for s in spec["option"]["series"]} == set(f.networks)
    assert {s["colorKey"]["dimension"] for s in spec["option"]["series"]} == {"network"}


def test_energy_balance_area_stacks_withdrawal_below_supply(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {
            "metric": "energy_balance",
            "groupby": ["carrier"],
            "filters": {"bus_carrier": "AC"},
            "step": "D",
            "kind": "area",
        },
    )
    series = spec["option"]["series"]
    assert all(s["stackStrategy"] == "all" for s in series)
    load = next(s for s in series if s["name"] == "load")
    assert load["stack"] == "withdrawal"
    assert {s["stack"] for s in series} == {"supply", "withdrawal"}
    assert any(v is not None and v < 0 for _, v in load["data"])


def test_a_sign_changing_series_is_drawn_as_its_two_parts() -> None:
    frame = pd.DataFrame(
        {
            "snapshot": pd.to_datetime(["2013-01-01", "2013-01-02", "2013-01-03"] * 2),
            "carrier": ["battery"] * 3 + ["solar"] * 3,
            "value": [5.0, -4.0, 0.0, 3.0, 3.0, 3.0],
        }
    )
    enc = Encoding(x="snapshot", series="carrier", time=True)
    option = lines(frame, enc, "MW", area=True).option
    battery = [s for s in option["series"] if s["name"] == "battery"]
    solar = [s for s in option["series"] if s["name"] == "solar"]
    assert len(solar) == 1
    assert [v for _, v in battery[0]["data"]] == [5.0, 0.0, 0.0]
    assert [v for _, v in battery[1]["data"]] == [0.0, -4.0, 0.0]
    assert [b["stack"] for b in battery] == ["supply", "withdrawal"]
    assert option["legend"]["data"] == ["battery", "solar"]
    # a plain line keeps one series whatever its signs
    assert len(lines(frame, enc, "MW", area=False).option["series"]) == 2


def test_stacked_areas_run_over_one_time_index() -> None:
    # the engine dropped solar's night and gas's idle hours: ECharts stacks a
    # time axis by array index, so every series must hold every stamp
    frame = pd.DataFrame(
        {
            "snapshot": pd.to_datetime(
                [
                    "2013-01-01 02:00",
                    "2013-01-01 03:00",
                    "2013-01-01 00:00",
                    "2013-01-01 01:00",
                    "2013-01-01 02:00",
                ]
            ),
            "carrier": ["solar"] * 2 + ["gas"] * 3,
            "value": [4.0, 6.0, 1.0, 2.0, 3.0],
        }
    )
    enc = Encoding(x="snapshot", series="carrier", time=True)
    series = lines(frame, enc, "MW", area=True).option["series"]
    stamps = [[x for x, _ in s["data"]] for s in series]
    assert stamps[0] == stamps[1]
    assert stamps[0][0] == "2013-01-01T00:00:00"
    assert len(stamps[0]) == 4
    by_name = {s["name"]: [v for _, v in s["data"]] for s in series}
    assert by_name["solar"] == [0.0, 0.0, 4.0, 6.0]
    assert by_name["gas"] == [1.0, 2.0, 3.0, 0.0]
    # a line leaves the missing stamp a gap
    plain = lines(frame, enc, "MW", area=False).option["series"]
    assert [v for _, v in plain[0]["data"]] == [None, None, 4.0, 6.0]


def test_float_noise_does_not_split_a_series() -> None:
    frame = pd.DataFrame(
        {
            "snapshot": pd.to_datetime(["2013-01-01", "2013-01-02"]),
            "carrier": ["ccgt", "ccgt"],
            "value": [50.0, -7e-15],
        }
    )
    enc = Encoding(x="snapshot", series="carrier", time=True)
    [series] = lines(frame, enc, "MW", area=True).option["series"]
    assert [v for _, v in series["data"]] == [50.0, 0.0]


def test_snapshot_time_on_x(stats_fixtures: FixtureStore) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {
            "metric": "energy_balance",
            "groupby": ["carrier"],
            "filters": {"bus_carrier": "AC"},
            "groupby_time": "none",
            "kind": "line",
        },
    )
    assert spec["encoding"]["x"] == "snapshot"
    assert spec["encoding"]["time"] is True
    assert spec["option"]["xAxis"]["type"] == "time"


def test_three_multi_valued_dimensions_refused_naming_the_leftover(
    stats_fixtures: FixtureStore,
) -> None:
    with pytest.raises(ChartRenderError, match="network") as raised:
        render(
            stats_fixtures,
            "comparison",
            {
                "metric": "installed_capacity",
                "groupby": ["carrier", "bus_carrier"],
                "kind": "bar",
            },
        )
    assert "filter each down to one value" in raised.value.detail
    with pytest.raises(ChartRenderError, match="bus_carrier"):
        render(
            stats_fixtures,
            "ac_dc_meshed",
            {
                "metric": "installed_capacity",
                "groupby": ["carrier", "bus", "bus_carrier"],
                "kind": "bar",
            },
        )


def test_component_collapses_on_additive_metrics() -> None:
    frame = pd.DataFrame(
        {
            "component": ["Generator", "Link"],
            "carrier": ["gas", "gas"],
            "value": [1.0, 2.0],
        }
    )
    data, enc, _ = assign_encoding(*synthetic(frame, groupby=["carrier"]))
    assert list(data["value"]) == [3.0]
    assert enc.x == "carrier"
    assert enc.series is None


def test_component_kept_when_grouped() -> None:
    frame = pd.DataFrame(
        {
            "component": ["Generator", "Link"],
            "carrier": ["gas", "wind"],
            "value": [1.0, 2.0],
        }
    )
    data, enc, _ = assign_encoding(*synthetic(frame, groupby=False))
    assert len(data) == 2
    assert (enc.x, enc.series) == ("component", "carrier")


def test_capacity_factor_refuses_component_sum() -> None:
    frame = pd.DataFrame(
        {
            "component": ["Generator", "Link"],
            "carrier": ["gas", "gas"],
            "value": [0.5, 0.2],
        }
    )
    with pytest.raises(ChartRenderError, match="set groupby=false") as raised:
        assign_encoding(
            *synthetic(frame, metric="capacity_factor", groupby=["carrier"])
        )
    assert "filter components down to one" in raised.value.detail
    assert "add component" not in raised.value.detail


def test_capacity_factor_single_component_is_fine() -> None:
    frame = pd.DataFrame(
        {
            "component": ["Generator", "Generator"],
            "carrier": ["gas", "wind"],
            "value": [0.5, 0.2],
        }
    )
    data, _, _ = assign_encoding(
        *synthetic(frame, metric="capacity_factor", groupby=["carrier"])
    )
    assert len(data) == 2


def test_single_valued_dimensions_do_not_count_and_become_notes() -> None:
    frame = pd.DataFrame(
        {
            "network": ["a", "a", "b", "b"],
            "snapshot": pd.to_datetime(["2025-01-01", "2025-01-02"] * 2),
            "bus_carrier": ["AC"] * 4,
            "value": [1.0, 2.0, 3.0, 4.0],
        }
    )
    data, enc, notes = assign_encoding(*synthetic(frame, groupby=["bus_carrier"]))
    assert (enc.x, enc.series, enc.time) == ("snapshot", "network", True)
    assert "bus_carrier" not in data.columns
    assert notes == ["bus_carrier: AC"]


def test_all_single_valued_frame_keeps_an_x() -> None:
    frame = pd.DataFrame(
        {"carrier": ["gas"], "bus": ["b0"], "value": [1.0]},
    )
    data, enc, notes = assign_encoding(*synthetic(frame, groupby=["carrier", "bus"]))
    assert enc.x == "bus"
    assert enc.series is None
    assert "bus" in data.columns
    assert notes == ["carrier: gas"]


def test_empty_frame_refused() -> None:
    frame = pd.DataFrame({"carrier": pd.Series([], dtype="string"), "value": []})
    with pytest.raises(ChartRenderError, match="drop_zero=false"):
        assign_encoding(*synthetic(frame, groupby=["carrier"]))


def test_a_fold_keeps_the_largest_series_and_sums_the_rest_as_other() -> None:
    frame = pd.DataFrame(
        {
            "snapshot": pd.to_datetime(["2013-01-01", "2013-01-02"] * 4),
            "carrier": ["wind"] * 2 + ["gas"] * 2 + ["oil"] * 2 + ["load"] * 2,
            "value": [5.0, 5.0, 3.0, 3.0, 1.0, 1.0, -8.0, -8.0],
        }
    )
    query: dict[str, Any] = {"metric": "supply", "groupby": ["carrier"]}
    data, enc, notes = assign_encoding(
        *synthetic(frame, **query, groupby_time="none"), fold=2
    )
    assert enc.series == "carrier"
    # the load's magnitude ranks it first; gas and oil fold, appended last
    assert list(data["carrier"].unique()) == ["wind", "load", "Other"]
    assert data.loc[data["carrier"] == "Other", "value"].tolist() == [4.0, 4.0]
    assert notes == ["carrier: 2 smaller series summed as Other"]
    # a fold wider than the series changes nothing
    same, _, notes = assign_encoding(
        *synthetic(frame, **query, groupby_time="none"), fold=4
    )
    assert same is not None
    assert len(same) == len(frame)
    assert notes == []


def test_float_noise_series_are_left_out_before_the_fold() -> None:
    # a balance that nets to 1e-8 MWh beside 1e8 ones is solver residue:
    # neither its own legend entry nor a share of Other
    frame = pd.DataFrame(
        {
            "snapshot": pd.to_datetime(["2013-01-01", "2013-01-02"] * 4),
            "carrier": ["wind"] * 2 + ["gas"] * 2 + ["oil"] * 2 + ["residue"] * 2,
            "value": [5e8, 5e8, 3e8, 3e8, 1e8, 1e8, 3e-8, -2e-8],
        }
    )
    query: dict[str, Any] = {"metric": "supply", "groupby": ["carrier"]}
    data, _enc, notes = assign_encoding(
        *synthetic(frame, **query, groupby_time="none"), fold=2
    )
    assert list(data["carrier"].unique()) == ["wind", "gas", "Other"]
    assert data.loc[data["carrier"] == "Other", "value"].tolist() == [1e8, 1e8]
    assert notes == [
        "carrier: 1 series left out, float noise",
        "carrier: 1 smaller series summed as Other",
    ]
    # under a wide fold the residue still goes, and nothing folds
    data, _enc, notes = assign_encoding(
        *synthetic(frame, **query, groupby_time="none"), fold=12
    )
    assert list(data["carrier"].unique()) == ["wind", "gas", "oil"]
    assert notes == ["carrier: 1 series left out, float noise"]


def test_a_facet_panel_of_residue_alone_goes_with_its_series() -> None:
    # the Other sector holds one carrier at 1e-13: the whole share of its
    # panel, yet residue against the frame, so the series and its panel go
    frame = pd.DataFrame(
        {
            "snapshot": pd.to_datetime(["2013-01-01", "2013-01-02"] * 3),
            "sector": ["Power"] * 4 + ["Other"] * 2,
            "carrier": ["wind"] * 2 + ["gas"] * 2 + ["machinery oil"] * 2,
            "value": [5e4, 5e4, 3e4, 3e4, 2e-13, 3e-13],
        }
    )
    query: dict[str, Any] = {"metric": "supply", "groupby": ["carrier"]}
    data, enc, notes = assign_encoding(
        *synthetic(frame, **query, groupby_time="none"), fold=12, facet="sector"
    )
    assert enc.facet == "sector"
    assert list(data["sector"].unique()) == ["Power"]
    assert list(data["carrier"].unique()) == ["wind", "gas"]
    assert notes == ["carrier: 1 series left out, float noise"]
    # a carrier real in one panel and residue in another keeps its name: the
    # residue rows go with their panel, and no series is left out
    frame.loc[frame["carrier"] == "machinery oil", "carrier"] = "gas"
    data, _enc, notes = assign_encoding(
        *synthetic(frame, **query, groupby_time="none"), fold=12, facet="sector"
    )
    assert list(data["sector"].unique()) == ["Power"]
    assert list(data["carrier"].unique()) == ["wind", "gas"]
    assert notes == []


PRICES: dict[str, Any] = {
    "metric": "prices",
    "groupby": ["bus_carrier"],
    "filters": {"bus_carrier": "AC"},
    "groupby_time": "mean",
    "step": "snapshot",
}


def test_duration_marks_the_mean_and_the_threshold_shares(
    stats_fixtures: FixtureStore,
) -> None:
    marks = {"mean": True, "above": [100.0], "below": [10.0]}
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {**PRICES, "marks": marks, "kind": "duration_curve"},
    )
    [series] = spec["option"]["series"]
    values = [point[1] for point in series["data"]]
    line = series["markLine"]
    assert line["label"] == {"show": True}
    mean, above, below = line["data"]
    assert mean["name"] == "mean"
    assert mean["yAxis"] == pytest.approx(sum(values) / len(values), rel=1e-3)
    assert above["yAxis"] == 100.0
    assert above["name"].startswith("≥ 100: ")
    assert above["name"].endswith("% of snapshots")
    assert above["label"]["formatter"] == "{b}"
    assert below["name"].startswith("≤ 10: ")
    # a threshold's share is printed on its line, or in the notes when the
    # lines sit too close for their labels, never both
    printed = above["label"]["show"]
    assert printed == below["label"]["show"]
    assert printed != any("≥ 100: " in note for note in spec["notes"])


def test_crowded_mark_lines_send_their_shares_to_the_notes() -> None:
    marks = DurationMarks(mean=True, above=[100.0], below=[10.0])
    spread = np.linspace(0.0, 400.0, 100)
    line, unprinted = _mark_line(spread, marks, labelled=True)
    assert unprinted == []
    assert all(item["label"]["show"] for item in line["data"][1:])
    spiky = np.concatenate([np.linspace(0.0, 150.0, 99), [3000.0]])
    line, unprinted = _mark_line(spiky, marks, labelled=True)
    assert [t[:6] for t in unprinted] == ["≥ 100:", "≤ 10: "]
    assert not any(item["label"]["show"] for item in line["data"][1:])
    assert line["label"] == {"show": True}


def test_marks_on_two_curves_go_unlabelled_into_the_notes(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    spec = render_spec(
        "statistics",
        {**PRICES, "marks": {"above": [100.0]}},
        f.records,
        f.networks,
        "duration_curve",
    ).model_dump()
    assert len(spec["option"]["series"]) == 2
    for series in spec["option"]["series"]:
        assert series["markLine"]["label"] == {"show": False}
    shares = [note for note in spec["notes"] if "≥ 100: " in note]
    assert len(shares) == 2
    assert all("% of snapshots" in note for note in shares)


def test_marks_are_refused_off_the_duration_curve(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(ChartRenderError, match="marks: the bar form draws no marks"):
        render(stats_fixtures, "ac_dc_meshed", {**PRICES, "marks": {"mean": True}})


def test_the_folded_series_is_coloured_as_the_other_sector(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(
        stats_fixtures, "ac_dc_meshed", {**BALANCE, "fold": 2, "kind": "area"}
    )
    other = [s for s in spec["option"]["series"] if s["name"] == "Other"]
    # one series, or its positive and negative parts, all in the Other grey
    assert other
    assert {str(s["colorKey"]) for s in other} == {
        str({"dimension": "sector", "value": "Other"})
    }
    carrier = spec["data"]["columns"].index("carrier")
    assert "Other" in {row[carrier] for row in spec["data"]["rows"]}


def test_too_many_series_refused_naming_dimension() -> None:
    n = MAX_SERIES + 1
    frame = pd.DataFrame(
        {
            "carrier": ["a"] * n + ["b"] * n,
            "bus": [f"c{i}" for i in range(n)] * 2,
            "value": 1.0,
        }
    )
    with pytest.raises(ChartRenderError, match="filter bus"):
        assign_encoding(*synthetic(frame, groupby=["carrier", "bus"]))


def test_param_order_does_not_change_the_spec(stats_fixtures: FixtureStore) -> None:
    one = {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"}
    two = dict(reversed(list(one.items())))
    assert render(stats_fixtures, "ac_dc_meshed", one) == render(
        stats_fixtures, "ac_dc_meshed", two
    )
    assert ENGINE_SALT == "54"


def test_registry_lists_statistics_with_its_six_forms() -> None:
    assert next(iter(SOURCES)) == "statistics"
    (info,) = [i for i in source_infos() if i.name == "statistics"]
    assert [f.name for f in info.forms] == list(get_args(StatisticsForm))
    assert {f.name for f in info.forms if f.needs_time} == {"duration_curve", "heatmap"}
    assert "kind" not in info.query_schema["properties"]
    assert set(FORMS["statistics"]) == set(get_args(StatisticsForm))


def test_a_missing_form_defaults_to_bar(stats_fixtures: FixtureStore) -> None:
    spec = render_form(
        stats_fixtures,
        "ac_dc_meshed",
        None,
        {"metric": "installed_capacity", "groupby": ["carrier"]},
    )
    assert (spec["source"], spec["form"]) == ("statistics", "bar")


def test_spec_data_is_the_encoded_frame(stats_fixtures: FixtureStore) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"},
    )
    assert spec["data"]["columns"] == ["carrier", "value"]
    assert len(spec["data"]["rows"]) == len(spec["option"]["series"][0]["data"])


@pytest.mark.parametrize(
    "metric", ["installed_capacity", "optimal_capacity", "expanded_capacity", "capex"]
)
def test_old_capacity_kinds_map_to_bars(
    stats_fixtures: FixtureStore, metric: str
) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {"metric": metric, "groupby": ["carrier"], "kind": "bar"},
    )
    assert spec["encoding"]["x"] == "carrier"


def test_old_energy_balance_kind(stats_fixtures: FixtureStore) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {
            "metric": "energy_balance",
            "groupby": ["carrier"],
            "filters": {"bus_carrier": "AC"},
            "step": "D",
            "kind": "area",
        },
    )
    assert spec["encoding"] == {"x": "step", "series": "carrier", "time": True}


def test_old_transmission_kind(stats_fixtures: FixtureStore) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {"metric": "transmission", "groupby": ["carrier"], "step": "D", "kind": "line"},
    )
    assert spec["encoding"]["x"] == "step"


def test_old_marginal_price_kind(stats_fixtures: FixtureStore) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {
            "metric": "prices",
            "groupby": ["bus_carrier"],
            "filters": {"bus_carrier": "AC"},
            "groupby_time": "mean",
            "step": "D",
            "kind": "line",
        },
    )
    assert spec["encoding"] == {"x": "step", "series": None, "time": True}
    assert spec["notes"] == ["bus_carrier: AC"]


# --- duration curve and heatmap forms ----------------------------------------


def test_duration_monotone_non_increasing_on_percent_grid(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render_form(stats_fixtures, "ac_dc_meshed", "duration_curve", BALANCE)
    series = spec["option"]["series"]
    assert series
    for s in series:
        xs = [x for x, _ in s["data"]]
        ys = [y for _, y in s["data"]]
        assert xs[0] == 0
        assert xs[-1] == 100
        assert len(xs) <= 500
        assert all(a >= b for a, b in pairwise(ys))
        assert s["colorKey"] == {"dimension": "carrier", "value": s["name"]}
    assert len({tuple(x for x, _ in s["data"]) for s in series}) == 1


def test_duration_multi_network_gives_per_network_series(
    stats_fixtures: FixtureStore,
) -> None:
    # network + snapshot + a retained single-valued bus_carrier: refused
    # before single-valued dimensions stopped counting against the slots.
    spec = render_form(
        stats_fixtures,
        "comparison",
        "duration_curve",
        {**BALANCE, "groupby": ["bus_carrier"]},
    )
    series = spec["option"]["series"]
    assert len(series) == 2
    assert [s["colorKey"]["dimension"] for s in series] == ["network", "network"]
    assert spec["encoding"] == {"x": "snapshot", "series": "network", "time": True}
    assert "bus_carrier: AC" in spec["notes"]
    for s in series:
        ys = [y for _, y in s["data"]]
        assert all(a >= b for a, b in pairwise(ys))


def test_heatmap_cell_count_is_steps_times_members(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render_form(
        stats_fixtures,
        "ac_dc_meshed",
        "heatmap",
        {
            "metric": "energy_balance",
            "groupby": ["carrier"],
            "filters": {"bus_carrier": "AC"},
            "step": "D",
        },
    )
    option = spec["option"]
    steps = option["xAxis"]["data"]
    members = option["yAxis"]["data"]
    assert members
    assert len(option["series"][0]["data"]) == len(steps) * len(members)
    vm = option["visualMap"]
    assert vm["colorKey"]["dimension"] == "value"
    assert vm["colorKey"]["value"] == "diverging"
    assert vm["min"] == -vm["max"]


@pytest.mark.parametrize("form", ["duration_curve", "heatmap"])
@pytest.mark.parametrize("extra", [{}, {"groupby_time": "none"}])
def test_static_metric_refused_up_front(
    stats_fixtures: FixtureStore, form: str, extra: dict[str, Any]
) -> None:
    with pytest.raises(ChartRenderError) as raised:
        render_form(
            stats_fixtures,
            "ac_dc_meshed",
            form,
            {"metric": "installed_capacity", "groupby": ["carrier"], **extra},
        )
    assert raised.value.detail == (
        "installed_capacity has no time axis; chart a time-resolved metric instead"
    )


@pytest.mark.parametrize("form", ["duration_curve", "heatmap"])
def test_time_axis_refusal_precedes_dimension_refusal(
    stats_fixtures: FixtureStore, form: str
) -> None:
    with pytest.raises(ChartRenderError) as raised:
        render_form(
            stats_fixtures,
            "comparison",
            form,
            {"metric": "energy_balance", "groupby": ["carrier"]},
        )
    assert raised.value.detail == NO_TIME


def test_heatmap_time_steps_sorted() -> None:
    frame = pd.DataFrame(
        {
            "snapshot": pd.to_datetime(["2030-01-02", "2030-01-01", "2030-01-02"]),
            "carrier": ["a", "a", "b"],
            "value": [1.0, 2.0, 3.0],
        }
    )
    drawn = heatmap(frame, Encoding(x="snapshot", series="carrier", time=True), None)
    steps = drawn.option["xAxis"]["data"]
    assert steps == sorted(steps)
    assert len(steps) == 2


def test_heatmap_string_steps_keep_first_seen_order() -> None:
    frame = pd.DataFrame(
        {
            "step": ["t1", "t10", "t2", "t1"],
            "carrier": ["a", "a", "a", "b"],
            "value": [1.0, 2.0, 3.0, 4.0],
        }
    )
    drawn = heatmap(frame, Encoding(x="step", series="carrier", time=True), None)
    assert drawn.option["xAxis"]["data"] == ["t1", "t10", "t2"]


FACET_CAPACITY: dict[str, Any] = {"metric": "optimal_capacity", "groupby": ["carrier"]}


def render_facet(
    store: FixtureStore,
    fixture: str,
    form: str,
    query: dict[str, Any],
    facet: str | None,
) -> dict[str, Any]:
    f = store.get(fixture)
    return render_spec(
        "statistics", query, f.records, f.networks, form, facet
    ).model_dump()


def test_two_networks_faceted_by_network_draw_two_titled_grids(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    spec = render_facet(
        stats_fixtures, "comparison", "stacked_bar", FACET_CAPACITY, "network"
    )
    option = spec["option"]
    assert len(option["grid"]) == 2
    assert [t["text"] for t in option["title"]] == list(f.networks)
    assert [t["labelKey"]["dimension"] for t in option["title"]] == ["network"] * 2
    assert spec["encoding"] == {"x": "carrier", "series": None, "time": False}


def test_carrier_facet_with_a_second_groupby_draws_it_as_x(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render_facet(
        stats_fixtures,
        "storage_hvdc",
        "stacked_bar",
        {"metric": "optimal_capacity", "groupby": ["carrier", "bus_carrier"]},
        "carrier",
    )
    assert spec["encoding"]["x"] == "bus_carrier"
    assert spec["encoding"]["series"] is None
    assert len(spec["option"]["grid"]) > 1
    # the carrier styles cover the faceted carriers
    titles = {t["text"] for t in spec["option"]["title"]}
    assert titles <= set(spec["carriers"])


def test_a_facet_outside_the_groupby_is_refused_naming_the_dimensions(
    stats_fixtures: FixtureStore,
) -> None:
    with pytest.raises(ChartRenderError) as raised:
        render_facet(
            stats_fixtures, "storage_hvdc", "bar", FACET_CAPACITY, "bus_carrier"
        )
    detail = raised.value.detail
    assert "facet 'bus_carrier' is not a dimension of this statistic" in detail
    assert "carrier" in detail
    assert detail.endswith("add bus_carrier to groupby to facet by it")


def test_a_structural_facet_advises_more_networks(
    stats_fixtures: FixtureStore,
) -> None:
    with pytest.raises(ChartRenderError) as raised:
        render_facet(stats_fixtures, "storage_hvdc", "bar", FACET_CAPACITY, "network")
    detail = raised.value.detail
    assert "groupby" not in detail
    assert detail.endswith("select more networks to facet by it")


def test_a_third_dimension_without_a_facet_suggests_one() -> None:
    frame = pd.DataFrame(
        {
            "carrier": ["a", "a", "b", "b"],
            "bus": ["x", "y", "x", "y"],
            "bus_carrier": ["p", "q", "p", "q"],
            "snapshot": ["t"] * 4,
            "value": 1.0,
        }
    )
    with pytest.raises(ChartRenderError, match=r"; or facet by one of them$"):
        assign_encoding(*synthetic(frame, groupby=["carrier", "bus", "bus_carrier"]))


def test_a_facet_sets_the_column_aside_before_the_axis_rule() -> None:
    frame = pd.DataFrame(
        {
            "carrier": ["a", "b", "a", "b"],
            "bus": ["x", "x", "y", "y"],
            "bus_carrier": ["p", "p", "p", "p"],
            "value": 1.0,
        }
    )
    data, enc, _ = assign_encoding(
        *synthetic(frame, groupby=["carrier", "bus", "bus_carrier"]), facet="bus"
    )
    assert enc.facet == "bus"
    assert (enc.x, enc.series) == ("carrier", None)
    assert "bus" in data.columns


def test_the_beyond_two_refusal_with_a_facet_does_not_repeat_the_suggestion() -> None:
    frame = pd.DataFrame(
        {
            "carrier": ["a", "b", "a", "b"],
            "bus": ["1", "2", "1", "2"],
            "bus_carrier": ["1", "1", "2", "2"],
            "country": ["1", "2", "2", "1"],
            "value": 1.0,
        }
    )
    with pytest.raises(ChartRenderError) as raised:
        assign_encoding(
            *synthetic(frame, groupby=["carrier", "bus", "bus_carrier", "country"]),
            facet="carrier",
        )
    assert "beyond the two" in raised.value.detail
    assert "facet by one of them" not in raised.value.detail


def test_facet_form_table_marks_the_five_cartesian_forms() -> None:
    assert {n for n, r in FORMS["statistics"].items() if r.facets} == {
        "bar",
        "stacked_bar",
        "line",
        "area",
        "duration_curve",
    }
    assert not any(
        r.facets
        for s, forms in FORMS.items()
        if s != "statistics"
        for r in forms.values()
    )
    (info,) = [i for i in source_infos() if i.name == "statistics"]
    assert {f.name for f in info.forms if f.facets} == {
        "bar",
        "stacked_bar",
        "line",
        "area",
        "duration_curve",
    }


def test_flows_on_buses_without_a_unit_read_in_mwh(
    stats_fixtures: FixtureStore,
) -> None:
    for metric in ("energy_balance", "supply"):
        spec = render(
            stats_fixtures,
            "ac_dc_meshed",
            {
                "metric": metric,
                "groupby": ["carrier"],
                "filters": {"bus_carrier": "AC"},
                "kind": "bar",
            },
        )
        assert spec["unit"] == ASSUMED_UNIT
        assert ASSUMED_NOTE in spec["notes"]


def test_a_unit_is_read_off_the_buses_or_left_out() -> None:
    assert _unit_text(" MWh_el ") == "MWh_el"
    assert _unit_text("None") == ""
    assert _unit_text(float("nan")) == ""
    carriers = {"AC", "AC battery", "gas"}
    assert _wanted(carriers, None) == carriers
    assert _wanted(carriers, "AC") == {"AC"}
    assert _wanted(carriers, "^AC") == {"AC", "AC battery"}
    assert _wanted(carriers, ["gas", "H2"]) == {"gas"}
    assert flow_unit("capacity_factor", None, []) == (None, None)


def test_a_duration_curve_asks_for_a_plot_as_wide_as_its_detail() -> None:
    assert detail([np.full(48, 50.0)]) == 1
    assert detail([np.array([60.0] * 25 + [0.0] * 23)]) == 2
    smooth = np.linspace(3000.0, 0.0, 2920)
    assert detail([smooth]) == 51

    def width(values: list[float]) -> int:
        frame = pd.DataFrame({"snapshot": range(len(values)), "value": values})
        enc = Encoding(x="snapshot", time=True)
        return duration(frame, enc, "EUR/MWh").option["plotWidth"]

    assert width([50.0] * 48) < width([60.0] * 25 + [0.0] * 23) < width(list(smooth))


def test_a_stacked_bar_over_networks_puts_the_networks_on_x() -> None:
    """A stack of networks adds up nothing: the structural column takes x and
    the carriers stack, one bar per network. A plain bar keeps carriers on x
    with a bar per network beside each other."""
    frame = pd.DataFrame(
        {
            "network": ["a", "a", "b", "b"],
            "carrier": ["wind", "gas"] * 2,
            "value": [5.0, 3.0, 6.0, 2.0],
        }
    )
    query: dict[str, Any] = {"metric": "system_cost", "groupby": ["carrier"]}
    _, stacked, _ = assign_encoding(*synthetic(frame, **query), stacked=True)
    assert (stacked.x, stacked.series) == ("network", "carrier")
    _, plain, _ = assign_encoding(*synthetic(frame, **query))
    assert (plain.x, plain.series) == ("carrier", "network")
    # one network: nothing structural is left, the rule is the plain one
    one = frame[frame["network"] == "a"].drop(columns="network")
    _, enc, _ = assign_encoding(*synthetic(one, **query), stacked=True)
    assert (enc.x, enc.series) == ("carrier", None)


def test_a_stacked_bar_over_two_networks_is_one_bar_per_network(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    spec = render(
        stats_fixtures,
        "comparison",
        {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "stacked_bar"},
    )
    assert spec["encoding"] == {"x": "network", "series": "carrier", "time": False}
    categories = spec["option"]["yAxis"]["data"]
    assert set(categories) == set(f.networks)
    assert {s["stack"] for s in spec["option"]["series"]} == {"total"}
    assert {s["colorKey"]["dimension"] for s in spec["option"]["series"]} == {"carrier"}
    # hovering a segment names that carrier alone, not the whole stack
    assert spec["option"]["tooltip"] == {"trigger": "item"}
    grouped = render(
        stats_fixtures,
        "comparison",
        {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"},
    )
    assert grouped["option"]["tooltip"]["trigger"] == "axis"


def test_a_time_resolved_flow_reads_in_power_unless_summed(
    stats_fixtures: FixtureStore,
) -> None:
    """The buses carry an energy unit; raw or averaged dispatch is power."""

    def unit(**time: Any) -> str | None:
        spec = render(
            stats_fixtures,
            "ac_dc_meshed",
            {
                "metric": "energy_balance",
                "groupby": ["carrier"],
                "filters": {"bus_carrier": "AC"},
                "kind": "line",
                **time,
            },
        )
        return spec["unit"]

    assert unit(groupby_time="none") == "MW"
    assert unit(groupby_time="mean", step="D") == "MW"
    assert unit(step="D") == "MWh"
    assert unit(groupby_time="sum", step="D") == "MWh"


def test_the_power_unit_keeps_the_prefix_and_the_suffix() -> None:
    from pypsa_app.backend.schemas.charts import StatisticsChartQuery
    from pypsa_app.backend.services.charts.sources.statistics import power_unit

    timed = Encoding(x="snapshot", series="carrier", time=True)
    raw = StatisticsChartQuery(metric="energy_balance", groupby_time="none")
    assert power_unit("GWh_el", raw, timed) == "GW_el"
    assert power_unit("MWh", raw, timed) == "MW"
    assert power_unit("currency / MWh", raw, timed) == "currency / MWh"
    assert power_unit(None, raw, timed) is None
    summed = StatisticsChartQuery(metric="energy_balance", step="D")
    assert power_unit("MWh", summed, timed) == "MWh"
    assert power_unit("MWh", raw, Encoding(x="carrier")) == "MWh"


def test_an_area_over_too_many_snapshots_is_refused_naming_the_cure(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services.charts.sources import statistics as module

    monkeypatch.setattr(module, "MAX_AREA_POINTS", 2)
    with pytest.raises(ChartRenderError, match="blurs") as raised:
        render(stats_fixtures, "ac_dc_meshed", {**BALANCE, "kind": "area"})
    assert 'groupby_time "mean"' in raised.value.detail
    assert "window" in raised.value.detail
    # a line over the same snapshots is fine, and so is the averaged area
    render(stats_fixtures, "ac_dc_meshed", {**BALANCE, "kind": "line"})


def test_a_fold_under_a_facet_keeps_each_panels_main_series() -> None:
    # Power: wind 100, load 90, oil 20; Heat: heat pump 5, heat load 4. By
    # size alone oil (20) would beat the whole heat panel; by share of its
    # panel the heat pump (5/9) and the heat load (4/9) outrank it
    frame = pd.DataFrame(
        {
            "snapshot": pd.to_datetime(["2013-01-01"] * 5),
            "sector": ["Power", "Power", "Power", "Heat", "Heat"],
            "carrier": ["wind", "load", "oil", "heat pump", "heat load"],
            "value": [100.0, -90.0, 20.0, 5.0, -4.0],
        }
    )
    query: dict[str, Any] = {"metric": "energy_balance", "groupby": ["carrier"]}
    data, enc, notes = assign_encoding(
        *synthetic(frame, **query, groupby_time="none"), facet="sector", fold=3
    )
    assert enc.facet == "sector"
    assert set(data["carrier"]) == {"wind", "heat pump", "heat load", "Other"}
    assert notes == ["carrier: 2 smaller series summed as Other"]


def _coupled_network() -> pypsa.Network:
    """Power, heat and gas at one place: wind and a gas supply, a heat pump
    and a gas boiler into the heat bus, a load on power and on heat; the
    buses in their own energy units."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2013-01-01", periods=3, freq="h"))
    carriers = ["AC", "heat", "gas", "wind", "gas supply", "heat pump", "boiler"]
    n.add("Carrier", [*carriers, "electricity", "heat demand"])
    n.add("Bus", "b", carrier="AC", unit="MWh_el")
    n.add("Bus", "b heat", carrier="heat", unit="MWh_th")
    n.add("Bus", "b gas", carrier="gas", unit="MWh_LHV")
    n.add(
        "Generator", "turbines", bus="b", carrier="wind", p_nom=20.0, marginal_cost=1.0
    )
    n.add(
        "Generator",
        "gas field",
        bus="b gas",
        carrier="gas supply",
        p_nom=100.0,
        marginal_cost=20.0,
    )
    n.add(
        "Link",
        "hp",
        bus0="b",
        bus1="b heat",
        carrier="heat pump",
        p_nom=2.0,
        efficiency=3.0,
    )
    n.add(
        "Link",
        "gas boiler",
        bus0="b gas",
        bus1="b heat",
        carrier="boiler",
        p_nom=20.0,
        efficiency=0.9,
    )
    n.add("Load", "homes", bus="b", carrier="electricity", p_set=5.0)
    n.add("Load", "radiators", bus="b heat", carrier="heat demand", p_set=8.0)
    return solved(n)


def test_a_sector_facet_draws_a_panel_per_sector_in_one_energy_unit(
    tmp_path: Path,
) -> None:
    record = tmp_path / "coupled.record"
    write_network_record(_coupled_network(), record)
    query: dict[str, Any] = {
        "metric": "energy_balance",
        "groupby": ["carrier", "bus_carrier"],
        "groupby_time": "none",
    }
    spec = render_spec("statistics", query, [record], ["n"], "area", "sector")
    assert [t["text"] for t in spec.option["title"]] == ["Power", "Heat", "Fuels"]
    # sectors differ in scale by nature: each panel keeps its own axis and unit
    assert all("min" not in axis for axis in spec.option["yAxis"])
    assert [axis["name"] for axis in spec.option["yAxis"]] == ["MW"] * 3
    assert spec.encoding.model_dump() == {
        "x": "snapshot",
        "series": "carrier",
        "time": True,
    }
    # MWh_el, MWh_th and MWh_LHV read together as energy, hourly as power
    assert spec.unit == "MW"
    assert any("read together as MWh" in note for note in spec.notes)
    # the heat pump draws on the power panel and supplies the heat panel
    rows = spec.data.rows
    columns = spec.data.columns
    by = {
        (r[columns.index("sector")], r[columns.index("carrier")]): r[
            columns.index("value")
        ]
        for r in rows
        if r[columns.index("carrier")] == "heat pump"
    }
    assert by["Power", "heat pump"] < 0 < by["Heat", "heat pump"]
    with pytest.raises(ChartRenderError, match="add bus_carrier to groupby"):
        render_spec(
            "statistics",
            {**query, "groupby": ["carrier"]},
            [record],
            ["n"],
            "area",
            "sector",
        )
