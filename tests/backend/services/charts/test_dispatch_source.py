"""The `dispatch` source on the `model_energy` fixture."""

from __future__ import annotations

import math
import uuid
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import DispatchData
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


def draw(
    store: FixtureStore,
    fixture: str = "model_energy",
    form: str = "storage",
    **query: Any,
) -> tuple[DispatchData, list[str]]:
    f = store.get(fixture)
    payload = render_payload("dispatch", query, f.records, f.networks, form)
    assert isinstance(payload.data, DispatchData)
    return payload.data, payload.notes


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


def test_storage_pick_is_the_one_that_cycles_most(stats_fixtures: FixtureStore) -> None:
    data, notes = draw(stats_fixtures)
    assert data.carrier == HYDROGEN
    assert data.form == "storage"
    assert data.layout == "stacked"
    assert (
        f"carrier: {HYDROGEN}, the one of 2 that cycles the most; "
        "set carrier to draw another"
    ) in notes


def test_generator_pick_is_the_one_that_supplies_most(
    stats_fixtures: FixtureStore,
) -> None:
    data, notes = draw(stats_fixtures, form="generator")
    assert data.carrier == "wind"
    assert (
        "carrier: wind, the one of 3 that supplies the most; "
        "set carrier to draw another"
    ) in notes


def test_named_carrier_adds_no_pick_note(stats_fixtures: FixtureStore) -> None:
    _data, notes = draw(stats_fixtures, carrier=HYDROGEN)
    assert not any(n.startswith("carrier:") for n in notes)


def test_layout_is_carried(stats_fixtures: FixtureStore) -> None:
    data, _ = draw(stats_fixtures, layout="single")
    assert data.layout == "single"


@pytest.mark.parametrize("carrier", [BATTERY, HYDROGEN])
def test_power_signs_and_lengths(stats_fixtures: FixtureStore, carrier: str) -> None:
    data, _ = draw(stats_fixtures, carrier=carrier)
    assert len(data.snapshots) == 2920
    assert data.snapshots[0] == "2019-01-01T00:00:00"
    assert data.output == []
    for series in (data.discharge, data.charge):
        assert len(series) == 2920
    assert all(v is None or v >= 0 for v in data.discharge)
    assert all(v is None or v <= 0 for v in data.charge)
    assert any(v for v in data.discharge)
    assert any(v for v in data.charge)


def test_battery_state_of_charge_is_the_storage_unit_sum(
    stats_fixtures: FixtureStore,
) -> None:
    data, _ = draw(stats_fixtures, carrier=BATTERY)
    n = stats_fixtures.get("model_energy").members[0].network
    expected = n.storage_units_t.state_of_charge.sum(axis=1).tolist()
    assert data.state_of_charge == pytest.approx(expected)
    assert data.energy_unit == "MWh"


def test_hydrogen_state_of_charge_is_the_store_sum(
    stats_fixtures: FixtureStore,
) -> None:
    data, _ = draw(stats_fixtures, carrier=HYDROGEN)
    n = stats_fixtures.get("model_energy").members[0].network
    assert data.state_of_charge == pytest.approx(n.stores_t.e.sum(axis=1).tolist())


def test_store_carrier_has_energy_but_no_power_capacity(
    stats_fixtures: FixtureStore,
) -> None:
    data, _ = draw(stats_fixtures, carrier=HYDROGEN)
    assert data.power_capacity is None
    assert data.energy_capacity is not None
    assert data.energy_capacity > 0
    assert data.energy_capacity == pytest.approx(
        capacity(stats_fixtures, HYDROGEN, ["Store", "StorageUnit"], storage=True)
    )


def test_storage_unit_capacity(stats_fixtures: FixtureStore) -> None:
    data, _ = draw(stats_fixtures, carrier=BATTERY)
    assert data.power_capacity == pytest.approx(
        capacity(stats_fixtures, BATTERY, ["StorageUnit"])
    )
    assert data.power_unit == "MW"


def test_generator_payload(stats_fixtures: FixtureStore) -> None:
    data, _ = draw(stats_fixtures, form="generator", carrier="wind")
    assert data.form == "generator"
    assert data.discharge == []
    assert data.charge == []
    assert data.state_of_charge is None
    assert data.energy_capacity is None
    assert len(data.output) == 2920
    assert data.power_capacity == pytest.approx(
        capacity(stats_fixtures, "wind", ["Generator"])
    )
    n = stats_fixtures.get("model_energy").members[0].network
    expected = n.generators_t.p["wind-Generator"].tolist()
    assert data.output == pytest.approx(expected)


@pytest.mark.parametrize(
    ("form", "carrier"),
    [("storage", BATTERY), ("storage", HYDROGEN), ("generator", "wind")],
)
def test_window_cuts_every_array(
    stats_fixtures: FixtureStore, form: str, carrier: str
) -> None:
    data, _ = draw(stats_fixtures, form=form, carrier=carrier, window=WEEK)
    assert len(data.snapshots) == 56
    assert data.snapshots[-1] == "2019-01-07T21:00:00"
    arrays = [data.output] if form == "generator" else [data.discharge, data.charge]
    if data.state_of_charge is not None:
        arrays.append(data.state_of_charge)
    assert all(len(a) == 56 for a in arrays)


def test_storage_readout_note(stats_fixtures: FixtureStore) -> None:
    _data, notes = draw(stats_fixtures, carrier=BATTERY)
    assert notes == ["14.9 GW power, 44.6 GWh energy, 365 days of 3-hourly dispatch"]


def test_store_readout_note_leaves_out_power(stats_fixtures: FixtureStore) -> None:
    _data, notes = draw(stats_fixtures, carrier=HYDROGEN, window=WEEK)
    assert notes == ["3.79 TWh energy, 7 days of 3-hourly dispatch"]


def test_generator_readout_note(stats_fixtures: FixtureStore) -> None:
    data, notes = draw(stats_fixtures, form="generator", carrier="wind")
    assert data.power_capacity is not None
    mean = sum(v for v in data.output if v is not None) / len(data.output)
    share = mean / data.power_capacity * 100
    note = next(n for n in notes if n.startswith("wind ran at"))
    assert note == f"wind ran at {share:.3g}% of its 32.5 GW over 365 days"


def test_no_value_is_non_finite(stats_fixtures: FixtureStore) -> None:
    data, _ = draw(stats_fixtures, carrier=HYDROGEN)
    for series in (data.discharge, data.charge, data.state_of_charge or []):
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
