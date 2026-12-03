"""The `dispatch` source on the `model_energy` fixture."""

from __future__ import annotations

import math
import uuid
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import ReferenceLine, TableData
from pypsa_app.backend.services.charts.registry import SOURCES
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import StatisticsFilters, StatisticsQuery, compute_statistics
from tests.backend.services.charts.helpers import render_payload
from tests.recordstats.fixtures import group_of
from tests.recordstats.networks import dispatch_network

if TYPE_CHECKING:
    from pathlib import Path

    from tests.recordstats.fixtures import FixtureStore

pytestmark = group_of("model_energy")

WEEK = {"start": "2019-01-01T00:00:00", "end": "2019-01-08T00:00:00"}
BATTERY = "battery storage"
HYDROGEN = "hydrogen storage"


class Drawn:
    """A dispatch table read back as one list per series."""

    def __init__(self, data: TableData) -> None:
        self.data = data
        self.encoding = data.encoding
        self.snapshots: list[str] = []
        self.by_series: dict[str, list[float | None]] = {}
        for stamp, series, value in data.rows:
            if series not in self.by_series:
                self.by_series[str(series)] = []
            if not self.snapshots or self.snapshots[-1] != stamp:
                self.snapshots.append(str(stamp))
            self.by_series[str(series)].append(value)  # type: ignore[arg-type]

    def line(self, series: str) -> ReferenceLine:
        return next(
            line for line in self.encoding.reference_lines if line.series == series
        )


def draw(
    store: FixtureStore,
    fixture: str = "model_energy",
    form: str = "storage",
    **query: Any,
) -> tuple[Drawn, list[str]]:
    f = store.get(fixture)
    payload = render_payload("dispatch", query, f.records, f.networks, form)
    assert isinstance(payload.data, TableData)
    return Drawn(payload.data), payload.notes


def capacity(
    store: FixtureStore, carrier: str, components: list[str], **options: Any
) -> float:
    f = store.get("model_energy")
    query = StatisticsQuery(
        metric="optimal_capacity",
        networks=f.networks,
        groupby=["carrier"],
        filters=StatisticsFilters(carrier=carrier, components=components),
        **options,
    )
    return float(compute_statistics(query, f.records).frame["value"].sum())


def test_registered() -> None:
    assert SOURCES["dispatch"].name == "dispatch"


def test_storage_is_a_table_of_three_series(stats_fixtures: FixtureStore) -> None:
    data, _ = draw(stats_fixtures, carrier=BATTERY)
    assert data.data.columns == ["snapshot", "series", "value"]
    enc = data.encoding
    assert (enc.x, enc.series, enc.time) == ("snapshot", "series", True)
    assert list(data.by_series) == ["Discharge", "Charge", "State of charge"]
    assert {n: (s.axis, s.unit, s.carrier) for n, s in enc.series_specs.items()} == {
        "Discharge": ("primary", "MW", BATTERY),
        "Charge": ("primary", "MW", BATTERY),
        "State of charge": ("secondary", "MWh", BATTERY),
    }
    assert len(data.data.rows) == 2920 * 3


def test_storage_reference_lines(stats_fixtures: FixtureStore) -> None:
    data, _ = draw(stats_fixtures, carrier=BATTERY)
    power = capacity(stats_fixtures, BATTERY, ["StorageUnit"])
    energy = capacity(stats_fixtures, BATTERY, ["Store", "StorageUnit"], storage=True)
    lines = data.encoding.reference_lines
    assert [(r.value, r.axis, r.series) for r in lines] == [
        (pytest.approx(power), "primary", "Discharge"),
        (pytest.approx(-power), "primary", "Discharge"),
        (pytest.approx(energy), "secondary", "State of charge"),
    ]
    assert [r.label for r in lines] == ["+14.9 GW", "\u221214.9 GW", "44.6 GWh"]


def test_extendable_storage_unit_lines_read_the_optimal_power(
    stats_fixtures: FixtureStore,
) -> None:
    data, _ = draw(stats_fixtures, carrier=BATTERY)
    units = stats_fixtures.get("model_energy").members[0].network.storage_units
    unit = units[units["carrier"] == BATTERY]
    assert unit["p_nom_extendable"].all()
    assert (unit["p_nom"] == 0).all()
    optimal = float(unit["p_nom_opt"].sum())
    assert optimal > 0
    lines = [
        (r.value, r.series, r.axis)
        for r in data.encoding.reference_lines
        if r.axis == "primary"
    ]
    assert lines == [
        (pytest.approx(optimal), "Discharge", "primary"),
        (pytest.approx(-optimal), "Discharge", "primary"),
    ]


def test_rows_are_ordered_by_snapshot_then_series(
    stats_fixtures: FixtureStore,
) -> None:
    data, _ = draw(stats_fixtures, carrier=BATTERY, window=WEEK)
    rows = data.data.rows
    assert [r[1] for r in rows[:6]] == ["Discharge", "Charge", "State of charge"] * 2
    stamps = [r[0] for r in rows]
    assert stamps == sorted(stamps)


def test_storage_pick_is_the_one_that_cycles_most(stats_fixtures: FixtureStore) -> None:
    data, notes = draw(stats_fixtures)
    assert data.encoding.series_specs["Discharge"].carrier == HYDROGEN
    assert data.encoding.layout == "stacked"
    assert (
        f"carrier: {HYDROGEN}, the one of 2 that cycles the most; "
        "set carrier to draw another"
    ) in notes


def test_generator_pick_is_the_one_that_supplies_most(
    stats_fixtures: FixtureStore,
) -> None:
    data, notes = draw(stats_fixtures, form="generator")
    assert data.encoding.series_specs["Output"].carrier == "wind"
    assert (
        "carrier: wind, the one of 3 that supplies the most; "
        "set carrier to draw another"
    ) in notes


def test_named_carrier_adds_no_pick_note(stats_fixtures: FixtureStore) -> None:
    _data, notes = draw(stats_fixtures, carrier=HYDROGEN)
    assert not any(n.startswith("carrier:") for n in notes)


@pytest.mark.parametrize(
    ("form", "query", "layout"),
    [
        ("storage", {}, "stacked"),
        ("storage", {"layout": "stacked"}, "stacked"),
        ("storage", {"layout": "single"}, "overlay"),
        ("generator", {}, "overlay"),
    ],
)
def test_layout_follows_the_query(
    stats_fixtures: FixtureStore, form: str, query: dict[str, str], layout: str
) -> None:
    data, _ = draw(stats_fixtures, form=form, **query)
    assert data.encoding.layout == layout


@pytest.mark.parametrize("carrier", [BATTERY, HYDROGEN])
def test_power_signs_and_lengths(stats_fixtures: FixtureStore, carrier: str) -> None:
    data, _ = draw(stats_fixtures, carrier=carrier)
    assert len(data.snapshots) == 2920
    assert data.snapshots[0] == "2019-01-01T00:00:00"
    for series in data.by_series.values():
        assert len(series) == 2920
    assert all(v is None or v >= 0 for v in data.by_series["Discharge"])
    assert all(v is None or v <= 0 for v in data.by_series["Charge"])
    assert any(v for v in data.by_series["Discharge"])
    assert any(v for v in data.by_series["Charge"])


def test_battery_state_of_charge_is_the_storage_unit_sum(
    stats_fixtures: FixtureStore,
) -> None:
    data, _ = draw(stats_fixtures, carrier=BATTERY)
    n = stats_fixtures.get("model_energy").members[0].network
    expected = n.storage_units_t.state_of_charge.sum(axis=1).tolist()
    assert data.by_series["State of charge"] == pytest.approx(expected)


def test_hydrogen_state_of_charge_is_the_store_sum(
    stats_fixtures: FixtureStore,
) -> None:
    data, _ = draw(stats_fixtures, carrier=HYDROGEN)
    n = stats_fixtures.get("model_energy").members[0].network
    assert data.by_series["State of charge"] == pytest.approx(
        n.stores_t.e.sum(axis=1).tolist()
    )


def test_store_carrier_has_energy_but_no_power_line(
    stats_fixtures: FixtureStore,
) -> None:
    data, _ = draw(stats_fixtures, carrier=HYDROGEN)
    lines = data.encoding.reference_lines
    assert [r.axis for r in lines] == ["secondary"]
    assert lines[0].value == pytest.approx(
        capacity(stats_fixtures, HYDROGEN, ["Store", "StorageUnit"], storage=True)
    )


def test_generator_payload(stats_fixtures: FixtureStore) -> None:
    data, _ = draw(stats_fixtures, form="generator", carrier="wind")
    assert list(data.by_series) == ["Output"]
    assert len(data.data.rows) == 2920
    spec = data.encoding.series_specs["Output"]
    assert (spec.axis, spec.unit, spec.carrier) == ("primary", "MW", "wind")
    [line] = data.encoding.reference_lines
    assert line.value == pytest.approx(capacity(stats_fixtures, "wind", ["Generator"]))
    assert (line.axis, line.series, line.label) == (
        "primary",
        "Output",
        "capacity 32.5 GW",
    )
    n = stats_fixtures.get("model_energy").members[0].network
    expected = n.generators_t.p["wind-Generator"].tolist()
    assert data.by_series["Output"] == pytest.approx(expected)


@pytest.mark.parametrize(
    ("form", "carrier", "series"),
    [("storage", BATTERY, 3), ("storage", HYDROGEN, 3), ("generator", "wind", 1)],
)
def test_window_cuts_every_series(
    stats_fixtures: FixtureStore, form: str, carrier: str, series: int
) -> None:
    data, _ = draw(stats_fixtures, form=form, carrier=carrier, window=WEEK)
    assert len(data.snapshots) == 56
    assert data.snapshots[-1] == "2019-01-07T21:00:00"
    assert len(data.data.rows) == 56 * series


def test_storage_readout_note(stats_fixtures: FixtureStore) -> None:
    _data, notes = draw(stats_fixtures, carrier=BATTERY)
    assert notes == ["14.9 GW power, 44.6 GWh energy, 365 days of 3-hourly dispatch"]


def test_store_readout_note_leaves_out_power(stats_fixtures: FixtureStore) -> None:
    _data, notes = draw(stats_fixtures, carrier=HYDROGEN, window=WEEK)
    assert notes == ["3.79 TWh energy, 7 days of 3-hourly dispatch"]


def test_generator_readout_note(stats_fixtures: FixtureStore) -> None:
    data, notes = draw(stats_fixtures, form="generator", carrier="wind")
    output = data.by_series["Output"]
    capacity_value = data.encoding.reference_lines[0].value
    assert isinstance(capacity_value, float)
    mean = sum(v for v in output if v is not None) / len(output)
    share = mean / capacity_value * 100
    note = next(n for n in notes if n.startswith("wind ran at"))
    assert note == f"wind ran at {share:.3g}% of its 32.5 GW over 365 days"


def test_no_value_is_non_finite(stats_fixtures: FixtureStore) -> None:
    data, _ = draw(stats_fixtures, carrier=HYDROGEN)
    for series in data.by_series.values():
        assert all(v is None or math.isfinite(v) for v in series)


def test_unsolved_record_is_refused(tmp_path: Path) -> None:
    path = tmp_path / uuid.uuid4().hex
    write_network_record(dispatch_network(), path)
    with pytest.raises(UnprocessableError, match="the network is not solved"):
        render_payload("dispatch", {}, [path], ["n"], "storage")


@pytest.mark.parametrize("fixture", ["multi_period", "stochastic_network"])
def test_non_flat_records_are_refused(
    stats_fixtures: FixtureStore, fixture: str
) -> None:
    with pytest.raises(
        UnprocessableError,
        match="dispatch draws single-period, deterministic networks only",
    ):
        draw(stats_fixtures, fixture=fixture)


def test_unknown_carrier_names_candidates(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(UnprocessableError) as raised:
        draw(stats_fixtures, carrier="nope")
    assert str(raised.value) == (
        f"carrier 'nope' is not a storage carrier; candidates: {BATTERY}, {HYDROGEN}"
    )


def test_wind_is_not_a_storage_carrier(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(UnprocessableError, match="not a storage carrier"):
        draw(stats_fixtures, carrier="wind")


def test_idle_window_is_refused(stats_fixtures: FixtureStore) -> None:
    night = {"start": "2019-01-01T00:00:00", "end": "2019-01-01T06:00:00"}
    with pytest.raises(UnprocessableError, match="carrier 'solar' never operates"):
        draw(stats_fixtures, form="generator", carrier="solar", window=night)


def test_a_storage_draw_has_three_rows_per_snapshot(
    stats_fixtures: FixtureStore,
) -> None:
    drawn, _ = draw(stats_fixtures, window=WEEK)
    assert len(drawn.data.rows) == 3 * len(drawn.snapshots)
