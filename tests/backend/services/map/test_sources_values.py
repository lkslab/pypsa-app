"""The map values service: parity, sparse inputs and validation."""

# `result.values` is the response's `values` field, not a DataFrame's.
# ruff: noqa: PD011

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.services.map.values import (
    network_source_values,
)
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import (
    AttributeNotFoundError,
    ComponentNotFoundError,
    RecordReader,
)
from tests.backend.services.map.helpers import _catalog_network, _dispatch_network
from tests.helpers.networks import (
    drop_record_rows,
    solved,
)

if TYPE_CHECKING:
    from pathlib import Path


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
