"""A record keys names record-wide, pypsa per type: the app renames, buses kept."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd
import pypsa

from pypsa_app.backend.services.record import (
    build_network,
    dedupe_component_names,
    write_network_record,
)

if TYPE_CHECKING:
    from pathlib import Path


def clashing_network() -> pypsa.Network:
    """pypsa-eur in miniature: load, store and carrier all named after the bus."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2030-01-01", periods=3, freq="h"))
    n.add("Carrier", "same")
    n.add("Carrier", "wind")
    n.add("Bus", "same", carrier="same")
    n.add("Load", "same", bus="same", carrier="same", p_set=[1.0, 2.0, 3.0])
    n.add("Store", "same", bus="same", carrier="same", e_nom=5.0)
    n.add("Generator", "turbine", bus="same", carrier="wind", p_nom=1.0)
    return n


def test_buses_keep_their_name_and_every_other_clashing_member_gains_its_type() -> None:
    n = clashing_network()

    assert dedupe_component_names(n) == 3

    assert n.buses.index.tolist() == ["same"]
    assert n.loads.index.tolist() == ["same [Load]"]
    assert n.stores.index.tolist() == ["same [Store]"]
    assert n.carriers.index.tolist() == ["same [Carrier]", "wind"]
    # The unclashing member is left alone.
    assert n.generators.index.tolist() == ["turbine"]


def test_dynamic_frames_follow_the_rename() -> None:
    n = clashing_network()
    dedupe_component_names(n)

    assert n.loads_t.p_set.columns.tolist() == ["same [Load]"]
    assert n.loads_t.p_set["same [Load]"].tolist() == [1.0, 2.0, 3.0]


def test_carrier_attributes_follow_a_renamed_carrier() -> None:
    n = clashing_network()
    dedupe_component_names(n)

    assert n.buses.carrier.tolist() == ["same [Carrier]"]
    assert n.loads.carrier.tolist() == ["same [Carrier]"]
    assert n.stores.carrier.tolist() == ["same [Carrier]"]
    assert n.generators.carrier.tolist() == ["wind"]


def test_members_still_point_at_their_bus() -> None:
    n = clashing_network()
    dedupe_component_names(n)

    assert n.loads.bus.tolist() == ["same"]
    assert n.stores.bus.tolist() == ["same"]


def test_a_second_pass_finds_nothing_to_do() -> None:
    n = clashing_network()
    dedupe_component_names(n)

    assert dedupe_component_names(n) == 0


def test_a_network_without_clashes_is_untouched() -> None:
    n = pypsa.Network()
    n.add("Bus", "b")
    n.add("Load", "demand", bus="b", p_set=1.0)

    assert dedupe_component_names(n) == 0
    assert n.loads.index.tolist() == ["demand"]


def test_a_clashing_network_round_trips_through_a_record(tmp_path: Path) -> None:
    n = clashing_network()

    write_network_record(n, tmp_path / "rec")
    back = build_network(tmp_path / "rec")

    assert back.buses.index.tolist() == ["same"]
    assert back.loads.index.tolist() == ["same [Load]"]
    assert back.loads.bus.tolist() == ["same"]
    assert back.loads_t.p_set["same [Load]"].tolist() == [1.0, 2.0, 3.0]
