"""The map source catalog, built on the record door's manifest metadata.

The first section exercises `RecordReader.attribute_specs`/`static_columns` directly
against a record in a temp directory, with no HTTP and no app/DB fixtures. A
hand-built network is written with `write_network_record`, as in
`tests/helpers/networks.py`, but kept local since nothing here needs a `Network` row.
"""

# `result.values` is the response's `values` field, not a DataFrame's.
# ruff: noqa: PD011

from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.project_networks import router as networks_router
from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.services.map.catalog import (
    BRANCH_COMPONENTS,
    EXCLUDED_METRICS,
    _attribute_entry,
    metric_targets,
    network_map_sources,
    statistic_query,
)
from pypsa_app.backend.services.map.values import (
    network_source_values,
    parse_source,
)
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import (
    METRICS,
    AttributeNotFoundError,
    ComponentNotFoundError,
    RecordReader,
    ResolvedAttribute,
    open_record,
)
from tests.helpers.networks import (
    RecordedNetwork,
    drop_record_rows,
    solved,
    write_record_network,
)

if TYPE_CHECKING:
    from pathlib import Path

    import httpx
    from fastapi import FastAPI

# --- record-door section: manifest specs and static column schema ---------


def _catalog_network() -> pypsa.Network:
    """A small network exercising every source-spec shape the catalog needs.

    `Bus.country` is a custom column the pypsa registry has no entry for
    (mirroring `ac_dc_meshed`'s `Bus.country`): frame-only, absent from the
    manifest. `Generator.efficiency` is connection-scoped (`bus="connection"`
    in the registry, since it is a per-port attribute) and time-varying.
    `Generator.p_nom` is an ordinary static attribute, `Generator.p_max_pu`
    is time-varying but component-scoped.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Bus", ["b0", "b1"])
    n.buses["country"] = ["DE", "FR"]
    n.add("Line", "l0", bus0="b0", bus1="b1", x=0.1, r=0.01, s_nom=100.0)
    n.add("Load", "load0", bus="b1", p_set=1.0)
    n.add(
        "Generator",
        "g0",
        bus="b0",
        p_nom=10.0,
        marginal_cost=1.0,
        efficiency=0.9,
    )
    return n


@pytest.fixture
def record_path(tmp_path: Path) -> Path:
    path = tmp_path / "record"
    write_network_record(_catalog_network(), path)
    return path


def test_a_static_manifest_attribute_reports_unit_default_and_time_varying(
    record_path: Path,
) -> None:
    with open_record(record_path) as reader:
        specs = reader.attribute_specs("Generator")

    spec = specs["p_nom"]
    assert spec["dtype"] == "DOUBLE"
    assert spec["default"] == 0.0
    assert spec["unit"] == "MW"
    assert spec["time_varying"] is False
    assert spec["connection"] is False


def test_a_time_varying_manifest_attribute_is_flagged(record_path: Path) -> None:
    with open_record(record_path) as reader:
        specs = reader.attribute_specs("Generator")

    assert specs["p_max_pu"]["time_varying"] is True


def test_a_connection_scoped_attribute_is_flagged(record_path: Path) -> None:
    with open_record(record_path) as reader:
        specs = reader.attribute_specs("Generator")

    assert specs["efficiency"]["connection"] is True


def test_a_time_varying_attributes_dtype_is_what_the_long_view_serves(
    record_path: Path,
) -> None:
    """`efficiency` is varying and its registry declaration is VARCHAR-typed, but the
    long view casts `value` to DOUBLE, so `dtype` must be `"DOUBLE"` or a numeric-only
    catalog build would drop it.
    """
    with open_record(record_path) as reader:
        specs = reader.attribute_specs("Generator")

    assert specs["efficiency"]["dtype"] == "DOUBLE"


def test_a_custom_column_is_static_and_a_declared_attribute(
    record_path: Path,
) -> None:
    """The record format grants a custom column to its type like any other."""
    with open_record(record_path) as reader:
        columns = reader.static_columns("Bus")
        specs = reader.attribute_specs("Bus")

    assert columns["country"] == "VARCHAR"
    assert specs["country"]["dtype"] == "VARCHAR"
    assert specs["country"]["time_varying"] is False


def test_static_columns_excludes_bookkeeping_columns(record_path: Path) -> None:
    with open_record(record_path) as reader:
        columns = reader.static_columns("Bus")

    assert "name" not in columns
    assert "scenario" not in columns
    assert "order_key" not in columns
    assert columns["v_nom"] == "DOUBLE"


def test_an_undeclared_type_gives_an_empty_attribute_spec_mapping(
    record_path: Path,
) -> None:
    with open_record(record_path) as reader:
        assert reader.attribute_specs("StorageUnit") == {}


def test_an_undeclared_type_raises_from_static_columns(record_path: Path) -> None:
    with open_record(record_path) as reader, pytest.raises(ComponentNotFoundError):
        reader.static_columns("StorageUnit")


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


def test_an_unknown_carrier_is_a_404_through_http(http_client: SourcesClient) -> None:
    assert http_client.sources(carrier="nonesuch").status_code == 404
    assert http_client.sources(carrier="AC").status_code == 200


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


def _dispatch_network() -> pypsa.Network:
    """Two AC buses, a line and a controllable link between them.

    `b0` carries a load its own generator cannot cover on its own, so the
    optimizer routes power such that `Bus.p` at `b0` comes out negative -
    exercising the long-source MIN scan `signed` reads from. `lk0`'s
    `p_min_pu` is pinned to -1 (a static override, not a snapshot series): the
    manifest default for `Link.p_min_pu` is 0.0, not negative, so this is a
    genuinely negative *value* row in the record's `input_p_min_pu` long view,
    not the default-negative branch (that one is covered directly against
    `_static_entry`, isolated from any MIN scan).
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "gas", "wind"])
    n.add("Bus", ["b0", "b1"], carrier="AC")
    n.add("Line", "l0", bus0="b0", bus1="b1", x=0.1, r=0.01, s_nom=100.0)
    n.add(
        "Link",
        "lk0",
        bus0="b1",
        bus1="b0",
        p_nom=50.0,
        p_min_pu=-1.0,
        carrier="wind",
    )
    n.add("Generator", "g0", bus="b0", p_nom=2.0, marginal_cost=10.0, carrier="gas")
    n.add("Generator", "g1", bus="b1", p_nom=50.0, marginal_cost=1.0, carrier="gas")
    n.add("Load", "load0", bus="b0", p_set=10.0)
    return n


@pytest.fixture
def dispatch_record_path(tmp_path: Path) -> Path:
    path = tmp_path / "dispatch-record"
    write_network_record(solved(_dispatch_network()), path)
    return path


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


# --- values service section ---------------------------------------------
#
# `network_source_values` is exercised for parity against the in-memory
# network a record is written from: the component's own static frame for a
# static source, `n.<component>_t.<attr>` resampled with pandas for a
# time-varying one.


# --- static parity: reuses `record_path` (`_catalog_network`, unsolved) ----


def test_static_line_s_nom_equals_the_component_frame(record_path: Path) -> None:
    n = _catalog_network()
    result = network_source_values(
        record_path, None, "branch", "a:Line.s_nom", step=None, start=None, end=None
    )

    assert result.time_varying is False
    assert result.steps is None
    assert result.members == sorted(n.lines.index)
    assert result.values == [
        [pytest.approx(v) for v in n.lines.loc[result.members, "s_nom"]]
    ]


def test_a_categorical_attribute_has_no_values_to_draw(record_path: Path) -> None:
    with pytest.raises(UnprocessableError, match="categorical"):
        network_source_values(
            record_path, None, "bus", "a:Bus.country", step=None, start=None, end=None
        )


# --- connection scoping: a three-port and a two-port Link -------------


def _connection_network() -> pypsa.Network:
    """A three-port and a two-port Link, sharing the `efficiency` attribute.

    `conv3`'s `efficiency`/`efficiency2` fold into one manifest attribute
    keyed per output bus (datarecord's own `bus="connection"` scoping), and
    the canonical (first output, lowest connection `order_key`) port must
    read back the same value `n.links.efficiency` reports - the
    `bus1`-relative one, never `efficiency2`'s `bus2` value.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "H2"])
    n.add("Bus", ["a0", "a1"], carrier="AC")
    n.add("Bus", "h0", carrier="H2")
    n.add(
        "Link",
        "conv3",
        bus0="a0",
        bus1="a1",
        bus2="h0",
        p_nom=5.0,
        efficiency=0.5,
        efficiency2=0.3,
    )
    n.add("Link", "plain", bus0="a0", bus1="a1", p_nom=5.0, efficiency=0.9)
    return n


@pytest.fixture
def connection_record_path(tmp_path: Path) -> Path:
    path = tmp_path / "connection-record"
    write_network_record(_connection_network(), path)
    return path


def test_link_efficiency_matches_the_component_frame(
    connection_record_path: Path,
) -> None:
    n = _connection_network()
    result = network_source_values(
        connection_record_path,
        None,
        "branch",
        "a:Link.efficiency",
        step=None,
        start=None,
        end=None,
    )

    assert result.time_varying is True
    expected = n.links["efficiency"].to_dict()
    for row in result.values:
        actual = dict(zip(result.members, row, strict=True))
        assert actual == pytest.approx(expected)


# --- output/aggregation parity and sparse `p_max_pu` fixtures -----------


def _values_dispatch_network(*, snapshots: pd.DatetimeIndex) -> pypsa.Network:
    """One Line and three parallel Links sharing `p_max_pu` in three shapes.

    `lk_series` carries a genuine per-snapshot override, `lk_scalar` a
    scalar (broadcast) override, `lk_default` none at all - the sparse
    fixtures the values service must coalesce (`per-snapshot row, broadcast
    row, default`) correctly. `lk_default` alone can always cover `load1`
    (`p_nom=20` against a peak demand of 5), so the other two may sit idle.
    """
    n = pypsa.Network()
    n.set_snapshots(snapshots)
    n.add("Carrier", ["AC", "gas"])
    n.add("Bus", ["b0", "b1"], carrier="AC")
    n.add("Line", "l0", bus0="b0", bus1="b1", s_nom=100.0, x=0.1, r=0.01)
    n.add(
        "Link",
        "lk_series",
        bus0="b0",
        bus1="b1",
        p_nom=20.0,
        p_max_pu=pd.Series([1.0, 0.4, 0.7, 0.6, 0.9, 0.3], index=n.snapshots),
    )
    n.add(
        "Link",
        "lk_scalar",
        bus0="b0",
        bus1="b1",
        p_nom=20.0,
        p_max_pu=0.3,
        efficiency=0.8,
    )
    n.add("Link", "lk_default", bus0="b0", bus1="b1", p_nom=20.0)
    n.add("Generator", "g0", bus="b0", p_nom=100.0, marginal_cost=1.0, carrier="gas")
    n.add(
        "Load",
        "load1",
        bus="b1",
        p_set=pd.Series([1.0, 3.0, 5.0, 2.0, 4.0, 1.5], index=n.snapshots),
    )
    return n


@pytest.fixture
def dispatch_values_network() -> pypsa.Network:
    """Six hourly snapshots from 22:00, so a `D` step carries weights [2, 4]."""
    n = _values_dispatch_network(
        snapshots=pd.date_range("2024-01-01 22:00", periods=6, freq="h")
    )
    return solved(n)


@pytest.fixture
def dispatch_values_record_path(
    tmp_path: Path, dispatch_values_network: pypsa.Network
) -> Path:
    path = tmp_path / "dispatch-values-record"
    write_network_record(dispatch_values_network, path)
    return path


def test_link_p0_daily_means_match_the_resampled_reference(
    dispatch_values_record_path: Path, dispatch_values_network: pypsa.Network
) -> None:
    result = network_source_values(
        dispatch_values_record_path,
        None,
        "branch",
        "a:Link.p0",
        step="D",
        start=None,
        end=None,
    )
    reference = dispatch_values_network.links_t.p0.resample("D").mean()

    assert result.steps.start == [ts.isoformat() for ts in reference.index]
    assert result.members == sorted(dispatch_values_network.links.index)
    for step_idx in range(len(reference.index)):
        for member_idx, name in enumerate(result.members):
            expected = float(reference.iloc[step_idx][name])
            assert result.values[step_idx][member_idx] == pytest.approx(
                expected, abs=1e-6
            )


def test_bus_marginal_price_daily_means_match_the_resampled_reference(
    dispatch_values_record_path: Path, dispatch_values_network: pypsa.Network
) -> None:
    result = network_source_values(
        dispatch_values_record_path,
        None,
        "bus",
        "a:Bus.marginal_price",
        step="D",
        start=None,
        end=None,
    )
    reference = dispatch_values_network.buses_t.marginal_price.resample("D").mean()

    assert result.members == sorted(dispatch_values_network.buses.index)
    for step_idx in range(len(reference.index)):
        for member_idx, name in enumerate(result.members):
            expected = float(reference.iloc[step_idx][name])
            assert result.values[step_idx][member_idx] == pytest.approx(
                expected, abs=1e-6
            )


def test_step_all_returns_the_whole_horizon_mean_for_a_mean_source(
    dispatch_values_record_path: Path, dispatch_values_network: pypsa.Network
) -> None:
    result = network_source_values(
        dispatch_values_record_path,
        None,
        "branch",
        "a:Link.p_max_pu",
        step="all",
        start=None,
        end=None,
    )
    reference = dispatch_values_network.get_switchable_as_dense(
        "Link", "p_max_pu"
    ).mean()

    assert result.steps is not None
    assert result.steps.start == [dispatch_values_network.snapshots[0].isoformat()]
    assert result.steps.weight == [6.0]
    for member_idx, name in enumerate(result.members):
        assert result.values[0][member_idx] == pytest.approx(
            float(reference[name]), abs=1e-6
        )


def test_a_windowed_request_matches_the_windows_resample(
    dispatch_values_record_path: Path, dispatch_values_network: pypsa.Network
) -> None:
    snapshots = list(dispatch_values_network.snapshots)
    start, end = snapshots[1], snapshots[4]

    result = network_source_values(
        dispatch_values_record_path,
        None,
        "branch",
        "a:Link.p0",
        step="snapshot",
        start=start,
        end=end,
    )
    reference = dispatch_values_network.links_t.p0.loc[snapshots[1:4]]

    assert result.steps.start == [ts.isoformat() for ts in snapshots[1:4]]
    for step_idx, ts in enumerate(snapshots[1:4]):
        for member_idx, name in enumerate(result.members):
            assert result.values[step_idx][member_idx] == pytest.approx(
                float(reference.loc[ts, name]), abs=1e-6
            )


def test_a_member_without_p_max_pu_overrides_reads_the_manifest_default(
    dispatch_values_record_path: Path,
) -> None:
    result = network_source_values(
        dispatch_values_record_path,
        None,
        "branch",
        "a:Link.p_max_pu",
        step="snapshot",
        start=None,
        end=None,
    )
    index = result.members.index("lk_default")

    assert all(row[index] == pytest.approx(1.0) for row in result.values)


def test_a_scalar_broadcast_member_reads_its_own_value_at_every_step(
    dispatch_values_record_path: Path,
) -> None:
    result = network_source_values(
        dispatch_values_record_path,
        None,
        "branch",
        "a:Link.p_max_pu",
        step="snapshot",
        start=None,
        end=None,
    )
    index = result.members.index("lk_scalar")

    assert all(row[index] == pytest.approx(0.3) for row in result.values)


def test_a_per_snapshot_series_member_matches_its_own_series(
    dispatch_values_record_path: Path, dispatch_values_network: pypsa.Network
) -> None:
    result = network_source_values(
        dispatch_values_record_path,
        None,
        "branch",
        "a:Link.p_max_pu",
        step="snapshot",
        start=None,
        end=None,
    )
    index = result.members.index("lk_series")
    expected = list(dispatch_values_network.links_t.p_max_pu["lk_series"])

    actual = [row[index] for row in result.values]
    assert actual == pytest.approx(expected)


# --- a member missing its output row entirely --------------------------


def _output_sparse_network() -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "gas"])
    n.add("Bus", ["b0", "b1"], carrier="AC")
    n.add(
        "Link",
        "lk_ext",
        bus0="b0",
        bus1="b1",
        p_nom=5.0,
        p_nom_extendable=True,
        p_nom_max=5.0,
        capital_cost=1.0,
    )
    n.add("Link", "lk_plain", bus0="b0", bus1="b1", p_nom=100.0)
    n.add("Generator", "g0", bus="b0", p_nom=50.0, marginal_cost=1.0, carrier="gas")
    n.add("Load", "load0", bus="b1", p_set=20.0)
    return n


def _drop_output_rows(record_path: Path, attribute: str, name: str) -> None:
    """Delete every `name` row from `record_path`'s `outputs/<attribute>.parquet`.

    A test-only surgical rewrite (in the style of
    the other record-surgery helpers): pypsa's own dense
    result frames always carry a row for every member (even inactive or
    non-extendable ones), so a genuinely row-less member can only be
    produced by editing the record directly.
    """
    drop_record_rows(
        record_path / "outputs" / f"{attribute}.parquet", "entity = ?", [name]
    )


@pytest.fixture
def output_sparse_record_path(tmp_path: Path) -> Path:
    n = _output_sparse_network()
    _status, condition = n.optimize(solver_name="highs", assign_all_duals=True)
    assert condition == "optimal", condition
    if "obj" in n.sub_networks.columns:
        n.sub_networks = n.sub_networks.drop(columns=["obj"])
    path = tmp_path / "output-sparse-record"
    write_network_record(n, path)
    _drop_output_rows(path, "mu_upper", "lk_plain")
    return path


def test_a_member_missing_its_output_row_reads_the_registry_default_not_zero(
    output_sparse_record_path: Path,
) -> None:
    """`Link.mu_upper`'s registry default is NaN, never 0 - a member with no
    row at all (`lk_plain`, surgically stripped) must read `None`
    (`clean_float(nan)`), not silently fall back to a plain 0.
    """
    result = network_source_values(
        output_sparse_record_path,
        None,
        "branch",
        "a:Link.mu_upper",
        step=None,
        start=None,
        end=None,
    )
    index = result.members.index("lk_plain")

    assert all(row[index] is None for row in result.values)
    # The fixture actually exercises the fallback: `lk_ext` kept its real,
    # non-null rows.
    kept_index = result.members.index("lk_ext")
    assert all(row[kept_index] is not None for row in result.values)


@pytest.fixture
def all_nan_dual_record_path(tmp_path: Path) -> Path:
    """`lk_plain`'s `mu_upper` present at every snapshot, but NULL-valued.

    Unlike `output_sparse_record_path`, no surgery is needed: pypsa itself
    writes an all-NaN `_t` column for a dual it never assigned, and the
    record stores that as a NULL `value` in an otherwise ordinary,
    per-snapshot row - the row is present, just NULL, which is a different
    shape than a genuinely absent row and must coalesce the same way.
    """
    n = _output_sparse_network()
    _status, condition = n.optimize(solver_name="highs", assign_all_duals=True)
    assert condition == "optimal", condition
    n.links_t.mu_upper["lk_plain"] = float("nan")
    if "obj" in n.sub_networks.columns:
        n.sub_networks = n.sub_networks.drop(columns=["obj"])
    path = tmp_path / "all-nan-dual-record"
    write_network_record(n, path)
    return path


def test_a_member_with_an_all_nan_dual_reads_the_registry_default_not_zero(
    all_nan_dual_record_path: Path,
) -> None:
    """A NULL-valued per-snapshot row must fall through the coalesce like a
    genuinely absent one, not read as 0. `SUM` skips a NULL `value` while
    `COUNT(*)` still counts the row as covered - without excluding NULLs from
    the covered set, that zeroes the (step_weight - covered_count) fallback
    term for a step that is actually fully uncovered, reading 0.0 instead of
    `Link.mu_upper`'s NaN (-> `None`) registry default.
    """
    result = network_source_values(
        all_nan_dual_record_path,
        None,
        "branch",
        "a:Link.mu_upper",
        step=None,
        start=None,
        end=None,
    )
    index = result.members.index("lk_plain")

    assert all(row[index] is None for row in result.values)
    kept_index = result.members.index("lk_ext")
    assert all(row[kept_index] is not None for row in result.values)


# --- a non-timestamp snapshot axis ---------------------------------------


def test_a_non_timestamp_axis_coerces_the_step_to_snapshot(tmp_path: Path) -> None:
    network = _dispatch_network()
    network.set_snapshots(range(2))
    dispatch_record_path = tmp_path / "positional-record"
    write_network_record(solved(network), dispatch_record_path)

    result = network_source_values(
        dispatch_record_path, None, "bus", "a:Bus.p", step="D", start=None, end=None
    )

    assert result.steps is not None
    assert result.steps.start == ["0", "1"]
    assert len(result.values) == 2

    all_result = network_source_values(
        dispatch_record_path, None, "bus", "a:Bus.p", step="all", start=None, end=None
    )
    assert all_result.steps is not None
    assert all_result.steps.start == ["0"]
    assert all_result.steps.weight == [2.0]


# --- validation: component and source resolution, injection safety ------


def _values(record_path: Path, target: str, source: str) -> Any:
    return network_source_values(
        record_path,
        None,
        target,  # type: ignore[arg-type]
        source,
        step=None,
        start=None,
        end=None,
    )


def test_an_absent_component_type_is_a_component_not_found_error(
    record_path: Path,
) -> None:
    with pytest.raises(ComponentNotFoundError):
        _values(record_path, "branch", "a:Transformer.s_nom")


def test_a_component_outside_map_components_is_a_component_not_found_error(
    record_path: Path,
) -> None:
    with pytest.raises(ComponentNotFoundError):
        _values(record_path, "branch", "a:Generator.p_nom")


def test_an_unknown_attribute_name_is_an_attribute_not_found_error(
    record_path: Path,
) -> None:
    with pytest.raises(AttributeNotFoundError):
        _values(record_path, "bus", "a:Bus.nonesuch")


def test_a_statistics_name_is_not_a_resolvable_attribute(record_path: Path) -> None:
    with pytest.raises(AttributeNotFoundError):
        _values(record_path, "bus", "a:Bus.installed_capacity")


def test_an_unknown_statistic_is_not_found(record_path: Path) -> None:
    with pytest.raises(NotFoundError):
        _values(record_path, "bus", "s:nonesuch")


def test_a_source_of_neither_form_is_unprocessable(record_path: Path) -> None:
    with pytest.raises(UnprocessableError):
        _values(record_path, "bus", "x:foo")


def test_an_injection_shaped_source_name_never_reaches_sql(
    record_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hostile source name is rejected by `resolve_source` before any SQL is built."""
    executed: list[str] = []
    original_query = RecordReader.query

    def _spy(
        self: RecordReader, sql: str, params: dict[str, object] | None = None
    ) -> pd.DataFrame:
        executed.append(sql)
        return original_query(self, sql, params)

    monkeypatch.setattr(RecordReader, "query", _spy)
    payload = "p; DROP TABLE x"

    with pytest.raises(AttributeNotFoundError):
        _values(record_path, "bus", f"a:Bus.{payload}")

    # `resolve_source` checks names without `RecordReader.query`, so the spy sees no
    # traffic and the payload must never appear in it.
    assert not any(payload in sql for sql in executed)


def test_an_output_source_on_an_unsolved_record_is_unknown(record_path: Path) -> None:
    with pytest.raises(AttributeNotFoundError):
        _values(record_path, "bus", "a:Bus.p")


# --- HTTP wiring: GET .../map/sources and GET .../map/values --------------
#
# Thin-adapter checks only: the route mounts, parses its query params, applies
# the shared `record_missing` 404 guard, and serializes exactly what the
# service already returns. The service's own behavior (catalog contents,
# value semantics) is covered above and in `services/map/catalog.py`'s other
# test sections - not re-verified here.


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((networks_router, "/projects"))


@dataclass(frozen=True)
class SourcesClient:
    client: TestClient
    record: RecordedNetwork

    def sources(self, **params: Any) -> httpx.Response:
        return self.record.get(self.client, "map/sources", **params)

    def values(self, **params: Any) -> httpx.Response:
        return self.record.get(self.client, "map/values", **params)


def _record_path_of(record: RecordedNetwork) -> Path:
    return record.record_dir


@pytest.fixture
def http_client(app: FastAPI, tmp_path: Path) -> SourcesClient:
    """One solved dispatch record, registered for HTTP calls.

    `_record_path_of` reads the same on-disk record `network_map_sources`/
    `network_source_values` can be called against directly, so a happy-path
    test can assert the HTTP body equals the service's own return value
    rather than re-deriving expectations by hand.
    """
    record = write_record_network(solved(_dispatch_network()), tmp_path)
    return SourcesClient(TestClient(app), record)


def test_the_sources_endpoint_returns_the_service_catalog(
    http_client: SourcesClient,
) -> None:
    expected = network_map_sources(_record_path_of(http_client.record), None)

    res = http_client.sources()

    assert res.status_code == 200, res.text
    assert res.json() == expected.model_dump(mode="json")


def test_the_values_endpoint_returns_the_service_payload(
    http_client: SourcesClient,
) -> None:
    expected = network_source_values(
        _record_path_of(http_client.record),
        None,
        "bus",
        "a:Bus.marginal_price",
        step=None,
        start=None,
        end=None,
    )

    res = http_client.values(target="bus", source="a:Bus.marginal_price")

    assert res.status_code == 200, res.text
    assert res.json() == expected.model_dump(mode="json")


def test_the_values_endpoint_passes_through_step_and_window(
    http_client: SourcesClient,
) -> None:
    start = pd.Timestamp("2024-01-01T00:00:00")
    end = pd.Timestamp("2024-01-01T01:00:00")
    expected = network_source_values(
        _record_path_of(http_client.record),
        None,
        "branch",
        "a:Link.p0",
        step="snapshot",
        start=start,
        end=end,
    )

    res = http_client.values(
        target="branch",
        source="a:Link.p0",
        step="snapshot",
        start=start.isoformat(),
        end=end.isoformat(),
    )

    assert res.status_code == 200, res.text
    assert res.json() == expected.model_dump(mode="json")
    # The window actually took effect (one snapshot of two), not merely
    # accepted and ignored.
    assert expected.steps is not None
    assert expected.steps.start == [start.isoformat()]


def test_a_missing_record_is_a_404_on_sources(http_client: SourcesClient) -> None:
    shutil.rmtree(http_client.record.record_dir)

    res = http_client.sources()

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network not found"


def test_a_missing_record_is_a_404_on_values(http_client: SourcesClient) -> None:
    shutil.rmtree(http_client.record.record_dir)

    res = http_client.values(target="bus", source="a:Bus.p")

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network not found"


def test_an_unknown_component_is_a_404_through_http(
    http_client: SourcesClient,
) -> None:
    res = http_client.values(target="branch", source="a:Generator.p_nom")

    assert res.status_code == 404, res.text


def test_an_unknown_source_is_a_404_through_http(http_client: SourcesClient) -> None:
    res = http_client.values(target="bus", source="s:nonesuch")

    assert res.status_code == 404, res.text


def test_a_malformed_source_is_a_422_through_http(http_client: SourcesClient) -> None:
    res = http_client.values(target="bus", source="x:foo")

    assert res.status_code == 422, res.text


def test_a_categorical_source_is_a_422_through_http(http_client: SourcesClient) -> None:
    res = http_client.values(target="bus", source="a:Bus.control")

    assert res.status_code == 422, res.text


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


def test_the_values_endpoint_accepts_a_catalog_ref(http_client: SourcesClient) -> None:
    sources = http_client.sources().json()
    statistic = sources["statistics"]["bus"][0]
    attribute = next(
        e for e in sources["attributes"]["Bus"] if e["name"] == "marginal_price"
    )

    for entry in (statistic, attribute):
        res = http_client.values(target="bus", source=entry["ref"])
        assert res.status_code == 200, res.text
