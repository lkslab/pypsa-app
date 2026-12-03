"""The compare scorecard: the fixed indicators, their frame and the renewable rule."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import ChartPayload, CompareChart
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.services.charts.sources import compare_scorecard
from pypsa_app.backend.services.charts.sources.compare_scorecard import (
    INDICATORS,
)
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import StatisticsQuery, compute_statistics
from tests.backend.services.charts.helpers import bound_over
from tests.recordstats.fixtures import group_of
from tests.recordstats.networks import solved
from tests.recordstats.sector_networks import sector_network

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pypsa

    from tests.recordstats.fixtures import FixtureStore

_Reading = compare_scorecard._Reading
pytestmark = group_of("scenarios")


def scorecard(
    ids: Sequence[str], records: Sequence[Path], **fields: Any
) -> ChartPayload:
    raw = {"source": "compare", "form": "scorecard", "networks": list(ids), **fields}
    definition = parse_definition(CompareChart.model_validate(raw))
    return render_definition(
        definition, bound_over("records", dict(zip(ids, records, strict=True)))
    )


def frame(payload: ChartPayload) -> pd.DataFrame:
    return pd.DataFrame(payload.data.rows, columns=payload.data.columns)


def test_the_indicator_table_is_fixed() -> None:
    assert [i[0] for i in INDICATORS] == [
        "system_cost",
        "net_co2",
        "electricity_price",
        "renewable_share",
        "new_generation_capacity",
        "storage_energy_capacity",
        "hydrogen_production",
        "curtailment",
    ]
    assert {i[0]: i[2] for i in INDICATORS} == {
        "system_cost": "lower",
        "net_co2": "lower",
        "electricity_price": "lower",
        "renewable_share": "higher",
        "new_generation_capacity": "none",
        "storage_energy_capacity": "none",
        "hydrogen_production": "none",
        "curtailment": "lower",
    }


def test_scorecard_frame_and_encoding(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = scorecard(f.networks, f.records)
    out = frame(payload)
    assert list(out.columns) == [
        "indicator",
        "network",
        "value",
        "unit",
        "change",
        "better",
    ]
    assert payload.data.encoding.model_dump() == {
        "x": "network",
        "series": "indicator",
        "time": False,
        "facet": None,
        "series_specs": {},
        "reference_lines": [],
        "layout": "overlay",
    }
    assert payload.unit is None
    assert list(dict.fromkeys(out["indicator"])) == [i[1] for i in INDICATORS]
    assert list(out["network"][:4]) == f.networks
    assert payload.reference == f.networks[0]


def test_change_is_the_percent_against_the_reference(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("scenarios")
    out = frame(scorecard(f.networks, f.records))
    cost = out[out["indicator"] == "System cost"].reset_index(drop=True)
    assert pd.isna(cost["change"][0])
    expected = (cost["value"] - cost["value"][0]) / cost["value"][0] * 100
    assert cost["change"][1:].to_numpy() == pytest.approx(expected[1:].to_numpy())
    explicit = frame(
        scorecard(f.networks, f.records, query={"reference": f.networks[1]})
    )
    cost = explicit[explicit["indicator"] == "System cost"].reset_index(drop=True)
    assert pd.isna(cost["change"][1])
    assert cost["change"][0] == pytest.approx(
        (cost["value"][0] - cost["value"][1]) / cost["value"][1] * 100
    )


def test_nuclear_is_not_renewable(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    record = f.records[0]
    query = StatisticsQuery(
        metric="supply",
        networks=["a"],
        groupby=["carrier"],
        filters={"bus_carrier": "AC", "components": ["Generator", "Link"]},
    )
    supply = compute_statistics(query, [record]).frame.groupby("carrier")["value"].sum()
    assert supply["nuclear"] > 0
    expected = supply[["onwind", "solar"]].sum() / supply.sum() * 100
    share = frame(scorecard(f.networks, f.records))
    share = share[share["indicator"] == "Renewable share of electricity"]
    assert share["value"].iloc[0] == pytest.approx(expected)
    with_nuclear = supply[["onwind", "solar", "nuclear"]].sum() / supply.sum() * 100
    assert share["value"].iloc[0] < with_nuclear


def test_an_indicator_measured_on_one_member_is_dropped(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("scenarios")
    c = stats_fixtures.get("comparison")
    ids = [f.networks[0], c.networks[0]]
    payload = scorecard(ids, [f.records[0], c.records[0]])
    shown = set(frame(payload)["indicator"])
    assert "Hydrogen production" not in shown
    assert "System cost" in shown
    assert any("Hydrogen production dropped" in n for n in payload.notes)


def test_no_indicator_left_is_refused(stats_fixtures: FixtureStore) -> None:
    """Every indicator measured on the first member only leaves none to draw."""
    f = stats_fixtures.get("scenarios")
    readers = compare_scorecard._READERS
    saved = dict(readers)
    for key, _, _ in INDICATORS:
        readers[key] = lambda m: _Reading(1.0 if m.id == f.networks[0] else None)
    try:
        with pytest.raises(
            UnprocessableError, match="no indicator measures two or more"
        ):
            scorecard(f.networks, f.records)
    finally:
        readers.update(saved)


def _with_transport(price: float, path: Path) -> Path:
    """The sector network plus an AC `DC` link and an `H2 pipeline` carrying a load."""
    n: pypsa.Network = sector_network(price)
    n.add("Carrier", ["DC", "H2 pipeline"])
    n.add("Bus", "elec east", carrier="AC")
    n.add("Load", "east load", bus="elec east", p_set=5.0)
    n.add(
        "Link",
        "dc east",
        bus0="elec north",
        bus1="elec east",
        p_nom=100.0,
        p_min_pu=-1.0,
        carrier="DC",
    )
    n.add("Bus", "H2 far", carrier="H2")
    n.add("Load", "H2 far load", bus="H2 far", p_set=1.0)
    n.add(
        "Link",
        "h2 pipe",
        bus0="H2 node",
        bus1="H2 far",
        p_nom=100.0,
        carrier="H2 pipeline",
    )
    write_network_record(solved(n), path)
    return path


def _supply(record: Path, bus_carrier: str) -> pd.Series:
    query = StatisticsQuery(
        metric="supply",
        networks=["a"],
        groupby=["carrier"],
        filters={"bus_carrier": bus_carrier, "components": ["Generator", "Link"]},
    )
    return compute_statistics(query, [record]).frame.groupby("carrier")["value"].sum()


def test_a_same_carrier_link_is_no_production(tmp_path: Path) -> None:
    records = [_with_transport(p, tmp_path / str(p)) for p in (0, 150)]
    out = frame(scorecard(["a", "b"], records))
    elec = _supply(records[0], "AC")
    h2 = _supply(records[0], "H2")
    assert elec["DC"] > 0
    assert h2["H2 pipeline"] > 0  # the engine counts the delivered end
    share = out[out["indicator"] == "Renewable share of electricity"]
    expected = elec[["onwind", "solar"]].sum() / elec.drop("DC").sum() * 100
    assert share["value"].iloc[0] == pytest.approx(expected)
    hydrogen = out[out["indicator"] == "Hydrogen production"]
    assert hydrogen["value"].iloc[0] == pytest.approx(h2.drop("H2 pipeline").sum())
