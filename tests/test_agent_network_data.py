"""The statistics profile and the use each carrier makes of a bus carrier."""

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.services.agent import network_data
from pypsa_app.backend.services.agent.network_data import (
    USE_DEMAND,
    USE_SUPPLY,
    USE_TRANSPORT,
    StatisticSpecError,
    _profile,
    _resolve_groups,
    _use_sectors_of,
    carrier_colours,
)


def _gas_network() -> pypsa.Network:
    """A gas bus and everything pypsa-eur hangs off one: plants into
    electricity, boilers into heat, an industry feed, a pipeline with its
    compression electricity at bus2, a methanation supply, a store and a
    generator."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    for name, carrier in (
        ("DE gas", "gas"),
        ("FR gas", "gas"),
        ("DE", "AC"),
        ("DE heat", "rural heat"),
        ("DE gas for industry", "gas for industry"),
        ("DE H2", "H2"),
        ("DE biogas", "biogas"),
        ("DE mystery", "widgets"),
    ):
        n.add("Bus", name, carrier=carrier)
    n.add("Link", "DE CCGT", bus0="DE gas", bus1="DE", carrier="CCGT")
    n.add("Link", "FR CCGT", bus0="FR gas", bus1="DE", carrier="CCGT")
    n.add(
        "Link", "DE boiler", bus0="DE gas", bus1="DE heat", carrier="rural gas boiler"
    )
    n.add(
        "Link",
        "DE industry",
        bus0="DE gas",
        bus1="DE gas for industry",
        carrier="gas for industry",
    )
    n.add(
        "Link",
        "DE -> FR",
        bus0="DE gas",
        bus1="FR gas",
        bus2="DE",
        carrier="gas pipeline",
    )
    n.add("Link", "DE SMR", bus0="DE gas", bus1="DE H2", carrier="SMR")
    n.add("Link", "DE Sabatier", bus0="DE H2", bus1="DE gas", carrier="Sabatier")
    n.add(
        "Link", "DE upgrade", bus0="DE biogas", bus1="DE gas", carrier="biogas to gas"
    )
    n.add("Link", "DE odd", bus0="DE gas", bus1="DE mystery", carrier="gas to widgets")
    n.add("Store", "DE gas store", bus="DE gas", carrier="gas store")
    n.add("Generator", "DE gas well", bus="DE gas", carrier="gas")
    n.add("Load", "DE gas load", bus="DE gas", carrier="gas demand")
    n.add("Carrier", "CCGT", color="#A85522")
    n.add("Carrier", "SMR", color="#870c71")
    n.add("Carrier", "gas", color="k")
    n.add("Carrier", "gas pipeline", color="")
    return n


def test_use_sectors_read_the_other_side_of_every_component() -> None:
    uses = _use_sectors_of(_gas_network(), "gas")

    assert uses == {
        "CCGT": "Power",
        "rural gas boiler": "Heat",
        "gas for industry": "Industry",
        "gas pipeline": USE_TRANSPORT,
        "SMR": "Hydrogen",
        "Sabatier": USE_SUPPLY,
        "biogas to gas": USE_SUPPLY,
        "gas to widgets": USE_DEMAND,
        "gas store": USE_TRANSPORT,
        "gas": USE_SUPPLY,
        "gas demand": "Fuels",
    }


def test_use_sector_groups_resolve_to_the_mapping_the_service_sums_by(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    n = _gas_network()
    monkeypatch.setattr(
        network_data,
        "NetworkService",
        lambda _path, **_k: type("S", (), {"n": n})(),
    )
    spec = {
        "key": "g",
        "statistic": "withdrawal",
        "parameters": {"groupby": "carrier", "bus_carrier": "gas"},
        "resample": "D",
        "drop": ["gas demand"],
        "groups": "use_sector",
    }

    ready, notes, uses = _resolve_groups(spec, ["x"])

    assert ready["groups"] == {
        "Demand": ["gas to widgets"],
        "Fuels": ["gas demand"],
        "Heat": ["rural gas boiler"],
        "Hydrogen": ["SMR"],
        "Industry": ["gas for industry"],
        "Power": ["CCGT"],
    }
    assert ready["drop"] == [
        "Sabatier",
        "biogas to gas",
        "gas",
        "gas demand",
        "gas pipeline",
        "gas store",
    ]
    assert ready["parameters"] == {
        "nice_names": False,
        "groupby": "carrier",
        "bus_carrier": "gas",
    }
    assert ready["resample"] == "D"
    assert notes[0].startswith("grouped by use of gas: Demand: gas to widgets; Fuels")
    assert notes[1] == (
        "left out as the fuel's own transport, storage or supply: Sabatier, "
        "biogas to gas, gas, gas pipeline, gas store"
    )
    assert uses["CCGT"] == "Power"

    plain, plain_notes, _ = _resolve_groups(
        {"key": "p", "statistic": "withdrawal", "parameters": {"nice_names": True}},
        ["x"],
    )
    assert plain["groups"] is None
    assert plain["parameters"] == {"nice_names": True}
    assert plain_notes == []

    with pytest.raises(StatisticSpecError, match=r"needs parameters\.bus_carrier"):
        _resolve_groups(
            {"key": "n", "statistic": "withdrawal", "groups": "use_sector"}, ["x"]
        )


def test_profile_names_the_rows_that_carry_the_total_and_the_flat_ones() -> None:
    frame = {
        "index": [
            ["Link", "a", "CCGT"],
            ["Link", "a", "gas DRI"],
            ["Link", "a", "SMR"],
        ],
        "columns": [["t0"], ["t1"], ["t2"]],
        "data": [[10.0, 20.0, 30.0], [5.0, 5.0, 5.0], [None, 0.5, "n/a"]],
        "carriers": ["CCGT", "SMR", "gas DRI"],
    }

    colours = {"CCGT": "#a85522", "gas": "#e05b09"}
    profile = _profile(
        frame, {"CCGT": "Power", "gas DRI": "Industry", "gas": "x"}, colours
    )

    assert profile == {
        "rows": 3,
        "columns": 3,
        "total_abs": 75.5,
        "max_abs": 30.0,
        "top_rows": [
            {"label": "Link / a / CCGT", "share_pct": 79.5},
            {"label": "Link / a / gas DRI", "share_pct": 19.9},
            {"label": "Link / a / SMR", "share_pct": 0.7},
        ],
        "flat_rows": ["Link / a / gas DRI"],
        "use_sector": {"CCGT": "Power", "gas DRI": "Industry"},
        "colours": {"CCGT": "#a85522"},
    }
    grouped = {**frame, "carriers": ["Power", "Industry"]}
    assert "colours" not in _profile(grouped, {}, colours)
    assert _profile({"index": [], "columns": [], "data": []}, {}, {}) == {
        "rows": 0,
        "columns": 0,
        "total_abs": 0.0,
        "max_abs": 0.0,
        "top_rows": [],
        "flat_rows": [],
    }


def test_carrier_colours_keep_the_hex_ones_the_reference_network_gives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    n = _gas_network()
    monkeypatch.setattr(
        network_data,
        "NetworkService",
        lambda _path, **_k: type("S", (), {"n": n})(),
    )

    colours = carrier_colours(["x"], ["CCGT", "SMR", "gas", "gas pipeline", "DRI"])

    assert colours == {"CCGT": "#a85522", "SMR": "#870c71"}
