"""The map source catalog (`network_map_sources`), built on the record door's
manifest metadata."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pandas as pd
import pypsa

from pypsa_app.backend.services.map.catalog import (
    BRANCH_COMPONENTS,
    EXCLUDED_METRICS,
    _attribute_entry,
    metric_targets,
    network_map_sources,
    statistic_query,
)
from pypsa_app.backend.services.map.values import parse_source
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import (
    METRICS,
    ResolvedAttribute,
    open_record,
)
from tests.backend.services.map.helpers import (
    _catalog_network,
)
from tests.support.networks import (
    solved,
)

if TYPE_CHECKING:
    from pathlib import Path


# --- catalog section: network_map_sources -----------------------------------


def test_country_is_listed_as_categorical_static_without_a_unit(
    record_path: Path,
) -> None:
    sources = network_map_sources(record_path, None)
    country = next(e for e in sources.attributes["Bus"] if e.name == "country")

    assert country.location == "static"
    assert country.dtype == "categorical"
    assert country.unit is None


def test_a_static_column_with_no_negative_default_or_value_is_unsigned(
    record_path: Path,
) -> None:
    sources = network_map_sources(record_path, None)
    v_nom = next(e for e in sources.attributes["Bus"] if e.name == "v_nom")

    assert v_nom.dtype == "numeric"
    assert v_nom.signed is False


def test_the_bus_topology_attribute_never_appears_as_a_column(
    record_path: Path,
) -> None:
    sources = network_map_sources(record_path, None)
    names = {entry.name for entry in sources.attributes["Line"]}

    assert "bus" not in names


def test_an_unsolved_record_reports_no_output_columns(record_path: Path) -> None:
    sources = network_map_sources(record_path, None)

    for entries in sources.attributes.values():
        assert all(entry.location != "output" for entry in entries)


def _expected(target: str) -> list[str]:
    return [
        m for m in METRICS if m not in EXCLUDED_METRICS and target in metric_targets(m)
    ]


def test_a_solved_records_statistics_follow_the_metric_targets(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)

    assert [e.name for e in sources.statistics["bus"]] == _expected("bus")
    assert [e.name for e in sources.statistics["branch"]] == _expected("branch")
    assert set(type(sources).model_fields) == {"statistics", "attributes"}


def test_transmission_is_branch_only_and_prices_and_nominal_capacity_are_absent(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)
    bus = {e.name for e in sources.statistics["bus"]}
    branch = {e.name for e in sources.statistics["branch"]}

    assert "transmission" in branch
    assert "transmission" not in bus
    assert not {"prices", "nominal_capacity"} & (bus | branch)
    assert not EXCLUDED_METRICS & (bus | branch)


def test_an_unsolved_record_lists_the_input_statistics_for_both_targets(
    record_path: Path,
) -> None:
    sources = network_map_sources(record_path, None)

    for target in ("bus", "branch"):
        names = [e.name for e in sources.statistics[target]]
        assert "installed_capacity" in names
        assert "installed_capex" in names
        assert "optimal_capacity" not in names
        assert "energy_balance" not in names


def test_the_branch_target_and_scope_follow_the_metric_scope() -> None:
    assert metric_targets("transmission") == {"branch"}
    assert metric_targets("prices") == frozenset()
    assert metric_targets("installed_capacity") == {"bus", "branch"}
    assert set(BRANCH_COMPONENTS) == {"Line", "Link", "Transformer"}


def test_energy_balance_reports_the_chosen_carriers_bus_unit(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["H2", "AC"])
    n.add("Bus", "h0", carrier="H2", unit="MWh_H2")
    n.add("Bus", "a0", carrier="AC")
    n.add("Generator", "g0", bus="h0", p_nom=1.0, carrier="H2", marginal_cost=1.0)
    n.add("Load", "l0", bus="h0", p_set=0.5)
    path = tmp_path / "h2-record"
    write_network_record(solved(n), path)

    sources = network_map_sources(path, "H2")
    entries = {e.name: e for e in sources.statistics["bus"]}
    branch = {e.name: e for e in sources.statistics["branch"]}

    assert entries["energy_balance"].unit == "MWh_H2"
    assert branch["transmission"].unit is None


def test_aggregation_follows_additivity_and_time_axis(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)
    entries = {e.name: e for e in sources.statistics["bus"]}

    assert entries["capacity_factor"].aggregation == "mean"
    assert entries["capacity_factor"].time_varying is True
    assert entries["energy_balance"].aggregation == "sum"
    assert entries["energy_balance"].signed is True
    assert entries["installed_capacity"].aggregation is None
    assert entries["installed_capacity"].time_varying is False


def test_a_record_with_no_bus_carrier_has_no_statistics(tmp_path: Path) -> None:
    n = pypsa.Network()
    path = tmp_path / "empty-record"
    write_network_record(n, path)

    sources = network_map_sources(path, None)

    assert sources.statistics == {"bus": [], "branch": []}


def test_statistic_query_builds_the_one_query() -> None:
    bus = statistic_query("energy_balance", "bus", "AC", step="all", is_datetime=True)
    assert bus.groupby == ["bus", "carrier"]
    assert bus.step is None
    assert bus.window is None
    assert bus.filters.bus_carrier == "AC"
    assert bus.networks == ["record"]

    start = datetime(2024, 1, 1, tzinfo=UTC)
    windowed = statistic_query(
        "energy_balance", "branch", "AC", step="D", start=start, is_datetime=True
    )
    assert windowed.groupby == ["name"]
    assert windowed.step == "D"
    assert windowed.window is not None
    assert windowed.filters.components == list(BRANCH_COMPONENTS)
    assert windowed.filters.at_port == 0
    assert windowed.drop_zero is False

    static = statistic_query(
        "installed_capacity", "bus", "AC", step="D", start=start, is_datetime=True
    )
    assert static.step is None
    assert static.window is None
    assert (
        statistic_query(
            "energy_balance", "bus", "AC", start=start, is_datetime=False
        ).window
        is None
    )


def test_columns_are_sorted_by_name(record_path: Path) -> None:
    sources = network_map_sources(record_path, None)
    names = [e.name for e in sources.attributes["Bus"]]

    assert names == sorted(names)


def test_a_timestamp_static_column_is_categorical_not_numeric(tmp_path: Path) -> None:
    """A DuckDB type outside the numeric whitelist (here `TIMESTAMP`) must read
    as categorical - a blacklist keying off `{VARCHAR, BOOLEAN}` would instead
    call it numeric, MIN-scan it, and hand back a nonsense `clean_float` default.
    """
    n = _catalog_network()
    n.buses["commissioned"] = pd.to_datetime(["2020-01-01", "2021-01-01"])
    path = tmp_path / "record"
    write_network_record(n, path)

    sources = network_map_sources(path, None)

    entry = next(e for e in sources.attributes["Bus"] if e.name == "commissioned")
    assert entry.dtype == "categorical"
    assert entry.signed is False


def test_a_static_column_name_needing_quoting_does_not_break_the_catalog(
    tmp_path: Path,
) -> None:
    """A space and a DuckDB reserved word (`order`) both need identifier
    quoting to survive interpolation into the `MIN(...)` scan - unquoted,
    either breaks the whole catalog with a parse error.
    """
    n = _catalog_network()
    n.buses["bus type"] = [-1.0, 2.0]
    n.buses["order"] = [3.0, 4.0]
    path = tmp_path / "record"
    write_network_record(n, path)

    sources = network_map_sources(path, None)  # must not raise

    names = {e.name for e in sources.attributes["Bus"]}
    assert {"bus type", "order"} <= names
    entry = next(e for e in sources.attributes["Bus"] if e.name == "bus type")
    # The quoted MIN scan still catches a genuine negative value.
    assert entry.signed is True


def test_a_static_column_name_carrying_a_sql_payload_is_inert(
    tmp_path: Path,
) -> None:
    """A malicious column name must not execute as SQL - DuckDB's Python
    `execute` runs a whole multi-statement string, so an unquoted name closing
    the `MIN(...)` early and appending a second statement would actually run
    it. Proven here by a payload that drops the very view it targets.
    """
    n = _catalog_network()
    payload = "x) FROM static_Bus; DROP TABLE static_Bus; --"
    n.buses[payload] = [1.0, 2.0]
    path = tmp_path / "record"
    write_network_record(n, path)

    sources = network_map_sources(path, None)  # must not raise, must not drop anything

    with open_record(path) as reader:
        untouched = reader.query(
            f"SELECT COUNT(*) AS n FROM {reader.static_view('Bus')}"
        )
        assert untouched["n"].iloc[0] == 2

    names = {e.name for e in sources.attributes["Bus"]}
    assert payload in names


class _StubReader:
    """The two reads `_attribute_entry` makes, with a chosen default and minimum."""

    def __init__(self, default: float, low: float | None) -> None:
        self.default = default
        self.low = low

    def resolve_attribute(self, component: str, attribute: str) -> ResolvedAttribute:
        return ResolvedAttribute(
            location="static",
            dtype="numeric",
            unit=None,
            default=self.default,
            time_varying=False,
            connection=False,
            aggregation="mean",
        )

    def attribute_range(
        self, component: str, attribute: str
    ) -> tuple[float | None, float | None]:
        return self.low, None


def test_a_negative_default_alone_marks_a_static_source_signed() -> None:
    """The default alone marks a source signed when every held value is non-negative."""
    entry = _attribute_entry(_StubReader(-1.0, 5.0), "Bus", "x")  # type: ignore[arg-type]

    assert entry.signed is True


def test_a_non_negative_default_and_value_leaves_a_static_source_unsigned() -> None:
    entry = _attribute_entry(_StubReader(0.0, 5.0), "Bus", "x")  # type: ignore[arg-type]

    assert entry.signed is False


def test_marginal_price_is_a_mean_time_varying_output_source(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)
    entry = next(e for e in sources.attributes["Bus"] if e.name == "marginal_price")

    assert entry.location == "output"
    assert entry.unit == "currency/MWh"
    assert entry.aggregation == "mean"
    assert entry.time_varying is True


def test_negative_dispatch_marks_the_bus_power_output_signed(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)
    entry = next(e for e in sources.attributes["Bus"] if e.name == "p")

    assert entry.signed is True


def test_a_link_pinned_to_a_negative_p_min_pu_is_signed(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)
    entry = next(e for e in sources.attributes["Link"] if e.name == "p_min_pu")

    assert entry.signed is True


def test_a_non_numeric_attribute_is_a_categorical_static_source_never_an_output(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)
    with open_record(dispatch_record_path) as reader:
        # The record's results are all numeric, so a non-numeric attribute
        # can only be an input column of the static frame.
        assert reader.static_columns("Bus")["control"] == "VARCHAR"
        assert "control" not in reader.outputs

    entry = next(e for e in sources.attributes["Bus"] if e.name == "control")
    assert entry.dtype == "categorical"
    assert entry.location == "static"


def test_every_catalog_entry_carries_its_kind_and_values_ref(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)

    for entries in sources.statistics.values():
        assert entries
        for entry in entries:
            assert entry.kind == "statistic"
            assert entry.ref == f"s:{entry.name}"
            assert parse_source(entry.ref) == ("statistic", entry.name)
    for component, entries in sources.attributes.items():
        assert entries
        for entry in entries:
            assert entry.kind == "attribute"
            assert entry.ref == f"a:{component}.{entry.name}"
            assert parse_source(entry.ref) == ("attribute", component, entry.name)
