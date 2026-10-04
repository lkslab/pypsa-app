"""Parity for the generic `attribute` kind against pandas on the in-memory
network, HTTP through the render route, in the style of
`tests/test_plots_timeseries.py`.

`resolve_source`/`time_varying_values`'s own behavior (sparse-row fallback,
categorical detection, connection scoping) is already covered by
`tests/test_map_sources.py`; this file only exercises this kind's own
reduction on top of that machinery - member ranking/`limit`, the
member/time-varying-across-the-horizon aggregation, and the heatmap frame
shape.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.plots import router as plots_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network
from tests.helpers.networks import (
    dispatch_network,
    drop_record_rows,
    solved,
    with_weightings,
    write_record_network,
)

if TYPE_CHECKING:
    import uuid

    import httpx
    from fastapi import FastAPI


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((plots_router, "/plots"))


@dataclass(frozen=True)
class PlotsClient:
    client: TestClient
    network_id: uuid.UUID

    def get(self, kind: str, **params: Any) -> httpx.Response:
        return self.client.post(
            "/plots/render",
            json={
                "kind": kind,
                "network_id": str(self.network_id),
                "params": params,
            },
        )

    def render(self, kind: str, **params: Any) -> dict[str, Any]:
        res = self.get(kind, **params)
        assert res.status_code == 200, res.text
        return res.json()


# --- over=member, a static source ------------------------------------------


def test_static_member_values_match_the_component_frame(
    app: FastAPI, tmp_path: Path
) -> None:
    n = dispatch_network()
    network_id = write_record_network(n, tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    body = plots.render("attribute", component="Link", source="p_nom", over="member")

    assert body["frame"]["columns"] == ["member", "value"]
    actual = dict(body["frame"]["rows"])
    expected = n.links["p_nom"].to_dict()
    assert actual == pytest.approx(expected)
    # Ranked by absolute value, largest first.
    ranked = sorted(expected, key=lambda m: abs(expected[m]), reverse=True)
    assert list(actual) == ranked


def test_member_limit_truncates_to_the_top_members(
    app: FastAPI, tmp_path: Path
) -> None:
    n = dispatch_network()
    network_id = write_record_network(n, tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    body = plots.render(
        "attribute", component="Link", source="p_nom", over="member", limit=2
    )

    rows = body["frame"]["rows"]
    assert len(rows) == 2
    expected_top = (
        n.links["p_nom"].abs().sort_values(ascending=False).index[:2].tolist()
    )
    assert [name for name, _ in rows] == expected_top


# --- over=member, a time-varying source aggregates over the whole horizon --


def test_time_varying_member_values_aggregate_over_the_whole_horizon(
    app: FastAPI, tmp_path: Path
) -> None:
    """`Link.p0`'s unit is `MW` (intensive), so the aggregation rule is
    `mean` - each member's value must equal its own whole-horizon mean, not a
    per-step value.
    """
    n = solved(dispatch_network())
    network_id = write_record_network(n, tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    body = plots.render("attribute", component="Link", source="p0", over="member")

    actual = dict(body["frame"]["rows"])
    for member, value in actual.items():
        assert value == pytest.approx(float(n.links_t.p0[member].mean()), abs=1e-6)


def test_time_varying_member_mean_is_exact_across_several_uneven_weekly_buckets(
    app: FastAPI, tmp_path: Path
) -> None:
    """Snapshots 3 days apart span three ISO weeks with different snapshot
    counts each (3, 2, 1) - proving the coarse-bucket reduction
    (`_member_time_varying_values`) still recovers the exact whole-horizon
    mean once there is more than the one trivial bucket every other fixture
    here collapses to (bucketing coarser than a snapshot at a time is only
    ever a query-size knob; it must never change the answer). Every
    snapshot is genuinely covered here - `test_time_varying_member_mean_and
    _sum_skip_a_single_null_snapshot` below is the partially-covered case.
    """
    n = solved(
        dispatch_network(snapshots=pd.date_range("2024-01-01", periods=6, freq="3D"))
    )
    network_id = write_record_network(n, tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    body = plots.render("attribute", component="Link", source="p0", over="member")

    actual = dict(body["frame"]["rows"])
    for member, value in actual.items():
        assert value == pytest.approx(float(n.links_t.p0[member].mean()), abs=1e-6)


def test_time_varying_member_sum_is_exact_across_several_uneven_weekly_buckets(
    app: FastAPI, tmp_path: Path
) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=6, freq="3D"))
    n.add("Carrier", ["AC", "hydrogen storage"])
    n.add("Bus", "b0", carrier="AC")
    n.add(
        "Store",
        "store_a",
        bus="b0",
        carrier="hydrogen storage",
        e_nom=100.0,
        e_set=pd.Series([1.0, 2.0, 3.0, 4.0, 5.0, 6.0], index=n.snapshots),
    )
    network_id = write_record_network(n, tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    body = plots.render("attribute", component="Store", source="e_set", over="member")

    actual = dict(body["frame"]["rows"])
    assert actual["store_a"] == pytest.approx(
        float(n.stores_t.e_set["store_a"].sum()), abs=1e-6
    )


def _null_row(
    record_path: Path, kind_dir: str, attribute: str, name: str, snapshot: object
) -> None:
    """Delete `record_path`'s `<kind_dir>/<attribute>.parquet` row for
    `(name, snapshot)` - `kind_dir` is `"inputs"` or `"outputs"`.

    Scoped to exactly one snapshot, unlike `_drop_output_rows` (which drops
    every row for a member): this produces a genuinely PARTIAL gap - some
    snapshots covered, one not - inside an otherwise fully-covered bucket,
    the shape `_member_time_varying_values`'s per-bucket-poisoning
    regression needed and the whole-member `_drop_output_rows` fixtures
    elsewhere in this file never exercise.
    """
    drop_record_rows(
        record_path / kind_dir / f"{attribute}.parquet",
        "entity = ? AND timestep = ?",
        [name, snapshot],
    )


def test_time_varying_member_mean_skips_a_single_null_snapshot(
    app: FastAPI, tmp_path: Path
) -> None:
    """`Link.mu_upper` is the shadow price of the link's own per-snapshot
    flow bound - genuinely time-varying and NaN-default, nonzero exactly at
    a snapshot where the link's flow saturates its `p_nom` (an expensive
    generator at `b1` picks up the rest). Nulling that one binding snapshot
    must still average the OTHER covered (mostly zero, one binding)
    snapshots (`pandas.mean`'s own `skipna=True`), not have the whole week
    it falls in wiped out by the fallback-fill regression this guards
    against: bucketing through `time_varying_values` would coalesce that
    one uncovered snapshot to the NaN default and poison the week's
    otherwise-genuine covered sum too - reproduced directly against this
    exact fixture at -33.0 (wrong) vs -19.8 (correct, matching
    `n.links_t.mu_upper["lk_ext"].drop(index=gap_snapshot).mean()`) before
    this fix.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=6, freq="3D"))
    n.add("Carrier", ["AC", "gas", "expensive"])
    n.add("Bus", ["b0", "b1"], carrier="AC")
    n.add("Link", "lk_ext", bus0="b0", bus1="b1", p_nom=5.0, carrier="gas")
    n.add("Generator", "g0", bus="b0", p_nom=50.0, marginal_cost=1.0, carrier="gas")
    n.add(
        "Generator",
        "g1",
        bus="b1",
        p_nom=50.0,
        marginal_cost=100.0,
        carrier="expensive",
    )
    n.add(
        "Load",
        "load0",
        bus="b1",
        p_set=pd.Series([1.0, 8.0, 3.0, 9.0, 1.0, 2.0], index=n.snapshots),
    )
    _status, condition = n.optimize(solver_name="highs", assign_all_duals=True)
    assert condition == "optimal", condition
    if "obj" in n.sub_networks.columns:
        n.sub_networks = n.sub_networks.drop(columns=["obj"])
    network_id = write_record_network(n, tmp_path)
    with new_session() as db:
        row = db.get(Network, network_id)
        record_path = Path(row.record_path)
    # The first binding snapshot (flow == p_nom, mu_upper != 0) - nulling a
    # genuinely nonzero covered value is what actually distinguishes the
    # buggy per-bucket fill from the fix; every other snapshot here reads
    # 0.0, which the bug happens to get right by accident.
    gap_snapshot = n.snapshots[1]
    _null_row(record_path, "outputs", "mu_upper", "lk_ext", gap_snapshot)
    plots = PlotsClient(TestClient(app), network_id)

    body = plots.render("attribute", component="Link", source="mu_upper", over="member")

    reference = n.links_t.mu_upper["lk_ext"].drop(index=gap_snapshot)
    actual = dict(body["frame"]["rows"])["lk_ext"]
    assert actual == pytest.approx(float(reference.mean()), abs=1e-6)


def test_time_varying_member_sum_skips_a_single_null_snapshot(
    app: FastAPI, tmp_path: Path
) -> None:
    """`Store.e_set` is `MWh` (sum-rule) and also NaN-default - the sum-rule
    counterpart of the mean-rule regression test above, against the same
    kind of genuinely-covered-but-for-one-gap series.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=6, freq="3D"))
    n.add("Carrier", ["AC", "hydrogen storage"])
    n.add("Bus", "b0", carrier="AC")
    n.add(
        "Store",
        "store_a",
        bus="b0",
        carrier="hydrogen storage",
        e_nom=100.0,
        e_set=pd.Series([1.0, 2.0, 3.0, 4.0, 5.0, 6.0], index=n.snapshots),
    )
    network_id = write_record_network(n, tmp_path)
    with new_session() as db:
        row = db.get(Network, network_id)
        record_path = Path(row.record_path)
    gap_snapshot = n.snapshots[2]
    _null_row(record_path, "inputs", "e_set", "store_a", gap_snapshot)
    plots = PlotsClient(TestClient(app), network_id)

    body = plots.render("attribute", component="Store", source="e_set", over="member")

    reference = n.get_switchable_as_dense("Store", "e_set")["store_a"].drop(
        index=gap_snapshot
    )
    actual = dict(body["frame"]["rows"])["store_a"]
    assert actual == pytest.approx(float(reference.sum()), abs=1e-6)


def test_time_varying_member_mean_uses_the_default_for_a_single_null_snapshot(
    app: FastAPI, tmp_path: Path
) -> None:
    """`Link.p_max_pu`'s registry default is finite (1.0) - the nulled
    snapshot must fall back to that default and count toward both the sum
    and the averaging count, unlike a NaN-default source's gap (which is
    skipped instead). Proves the fix's two branches (skip vs default-fill)
    are actually chosen per the fallback's own value, not a source-level
    assumption.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=6, freq="3D"))
    n.add("Carrier", ["AC"])
    n.add("Bus", ["b0", "b1"], carrier="AC")
    n.add(
        "Link",
        "lk_series",
        bus0="b0",
        bus1="b1",
        p_nom=20.0,
        p_max_pu=pd.Series([1.0, 0.4, 0.7, 0.6, 0.9, 0.3], index=n.snapshots),
    )
    network_id = write_record_network(n, tmp_path)
    with new_session() as db:
        row = db.get(Network, network_id)
        record_path = Path(row.record_path)
    gap_snapshot = n.snapshots[2]
    _null_row(record_path, "inputs", "p_max_pu", "lk_series", gap_snapshot)
    plots = PlotsClient(TestClient(app), network_id)

    body = plots.render("attribute", component="Link", source="p_max_pu", over="member")

    reference = n.get_switchable_as_dense("Link", "p_max_pu")["lk_series"].copy()
    reference.loc[gap_snapshot] = 1.0  # Link.p_max_pu's own registry default
    actual = dict(body["frame"]["rows"])["lk_series"]
    assert actual == pytest.approx(float(reference.mean()), abs=1e-6)


# --- over=time, a time-varying input source --------------------------------


def test_time_series_of_a_mean_rule_input_matches_the_switchable_frame(
    app: FastAPI, tmp_path: Path
) -> None:
    """`Load.p_set` is `MW` (mean rule): the per-step value is the average,
    across every load, of each load's own per-step mean - matching
    `get_switchable_as_dense` (which broadcasts a scalar override like
    `load1`'s the same way the record's own coalesce does).
    """
    n = dispatch_network()
    network_id = write_record_network(n, tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    body = plots.render(
        "attribute", component="Load", source="p_set", over="time", step="snapshot"
    )

    assert body["frame"]["columns"] == ["step", "value"]
    dense = n.get_switchable_as_dense("Load", "p_set")
    reference = dense.mean(axis=1)
    reference.index = [ts.isoformat() for ts in reference.index]

    actual = dict(body["frame"]["rows"])
    for step, value in reference.items():
        assert actual[step] == pytest.approx(float(value), abs=1e-6)


def test_automatic_step_gives_per_snapshot_buckets_on_a_short_horizon(
    app: FastAPI, tmp_path: Path
) -> None:
    """No `step` at all, the client's `Automatic` option, must still
    resolve to a genuine multi-bucket series here, not the map lens' own
    whole-horizon `"all"` default. The fixture's 6-hour span is well under
    the plots package's own automatic-default snapshot threshold (72h).
    """
    n = dispatch_network()
    network_id = write_record_network(n, tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    body = plots.render("attribute", component="Load", source="p_set", over="time")

    assert len(body["frame"]["rows"]) == 6


def _store_network() -> pypsa.Network:
    """Two stores sharing `e_set`, an `MWh` (sum-rule) time-varying input."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=4, freq="h"))
    n.add("Carrier", ["AC", "hydrogen storage"])
    n.add("Bus", "b0", carrier="AC")
    n.add(
        "Store",
        "store_a",
        bus="b0",
        carrier="hydrogen storage",
        e_nom=100.0,
        e_set=pd.Series([1.0, 2.0, 3.0, 4.0], index=n.snapshots),
    )
    n.add(
        "Store",
        "store_b",
        bus="b0",
        carrier="hydrogen storage",
        e_nom=50.0,
        e_set=pd.Series([5.0, 5.0, 5.0, 5.0], index=n.snapshots),
    )
    return n


def test_time_series_of_a_sum_rule_input_matches_the_switchable_frame(
    app: FastAPI, tmp_path: Path
) -> None:
    n = _store_network()
    network_id = write_record_network(n, tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    body = plots.render(
        "attribute", component="Store", source="e_set", over="time", step="snapshot"
    )

    dense = n.get_switchable_as_dense("Store", "e_set")
    reference = dense.sum(axis=1)
    reference.index = [ts.isoformat() for ts in reference.index]

    actual = dict(body["frame"]["rows"])
    for step, value in reference.items():
        assert actual[step] == pytest.approx(float(value), abs=1e-6)


def test_heatmap_frame_carries_every_kept_member_at_every_step(
    app: FastAPI, tmp_path: Path
) -> None:
    n = _store_network()
    network_id = write_record_network(n, tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    body = plots.render(
        "attribute",
        component="Store",
        source="e_set",
        over="time",
        chart="heatmap",
        step="snapshot",
        limit=2,
    )

    assert body["frame"]["columns"] == ["step", "member", "value"]
    rows = body["frame"]["rows"]
    steps = sorted({r[0] for r in rows})
    members = sorted({r[1] for r in rows})
    assert len(steps) == 4
    assert members == ["store_a", "store_b"]
    assert len(rows) == len(steps) * len(members)

    dense = n.get_switchable_as_dense("Store", "e_set")
    by_step_member = {
        (ts.isoformat(), member): float(dense.loc[ts, member])
        for ts in dense.index
        for member in dense.columns
    }
    for step, member, value in rows:
        assert value == pytest.approx(by_step_member[(step, member)], abs=1e-6)


# --- an output source with dropped rows falls back to the registry default -


def _sparse_output_network() -> pypsa.Network:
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

    Mirrors `test_map_sources._drop_output_rows`: pypsa's own dense result
    frames always carry a row for every member, so a genuinely row-less
    member can only be produced by editing the record directly.
    """
    drop_record_rows(
        record_path / "outputs" / f"{attribute}.parquet", "entity = ?", [name]
    )


@pytest.fixture
def sparse_output_record(app: FastAPI, tmp_path: Path) -> PlotsClient:
    n = _sparse_output_network()
    _status, condition = n.optimize(solver_name="highs", assign_all_duals=True)
    assert condition == "optimal", condition
    if "obj" in n.sub_networks.columns:
        n.sub_networks = n.sub_networks.drop(columns=["obj"])
    network_id = write_record_network(n, tmp_path)
    with new_session() as db:
        row = db.get(Network, network_id)
        record_path = Path(row.record_path)
    _drop_output_rows(record_path, "mu_upper", "lk_plain")
    return PlotsClient(TestClient(app), network_id)


def test_a_member_missing_its_output_row_falls_back_to_the_registry_default(
    sparse_output_record: PlotsClient,
) -> None:
    """`Link.mu_upper`'s registry default is NaN, never 0 - the stripped
    member must come back `None`. `over="member"`'s own
    `_member_time_varying_values` reimplements the sparse-row coalesce over
    the whole horizon rather than reusing `statistics.sources.time_varying_values`
    (see its own docstring for why); this proves it applies the same
    NaN-default fallback rule, not a different one.
    """
    body = sparse_output_record.render(
        "attribute", component="Link", source="mu_upper", over="member"
    )

    actual = dict(body["frame"]["rows"])
    assert actual["lk_plain"] is None
    assert actual["lk_ext"] is not None


def test_heatmap_option_omits_missing_cells_and_keeps_visualmap_finite(
    sparse_output_record: PlotsClient,
) -> None:
    """`lk_plain` has no `mu_upper` row at all and a NaN registry default, so
    every one of its heatmap cells is missing. `pd.DataFrame(records)`
    upcasts that column's `None`s to NaN - `options.heatmap`'s own `is not
    None` filter does not catch a NaN, so an unguarded pivot would leak NaN
    into the ECharts series data and into the `visualMap` min/max scan.
    """
    body = sparse_output_record.render(
        "attribute",
        component="Link",
        source="mu_upper",
        over="time",
        chart="heatmap",
        limit=2,
    )

    series_data = body["option"]["series"][0]["data"]
    steps = body["option"]["xAxis"]["data"]
    members = body["option"]["yAxis"]["data"]
    assert "lk_plain" in members
    assert "lk_ext" in members
    # Every `lk_plain` cell is missing - only `lk_ext`'s steps ever appear.
    assert len(series_data) == len(steps)
    assert all(value is not None for _, _, value in series_data)

    visual_map = body["option"]["visualMap"]
    assert isinstance(visual_map["min"], int | float)
    assert isinstance(visual_map["max"], int | float)
    assert not math.isnan(visual_map["min"])
    assert not math.isnan(visual_map["max"])


# --- A3: an all-uncovered NaN-default SUM member reads None, not 0.0 -------


def _sparse_storage_network() -> pypsa.Network:
    """Two StorageUnits so dropping `su0`'s `state_of_charge` rows still
    leaves the output attribute itself present in the record (`su1` keeps
    its rows) - only `su0` is the all-uncovered case A3 guards against.
    `state_of_charge` is a `"sum"`-aggregated (`MWh`) source with a NaN
    registry default.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "gas", "battery"])
    n.add("Bus", "b0", carrier="AC")
    n.add("Generator", "g0", bus="b0", p_nom=50.0, marginal_cost=1.0, carrier="gas")
    n.add("StorageUnit", ["su0", "su1"], bus="b0", carrier="battery", p_nom=10.0)
    n.add("Load", "load0", bus="b0", p_set=20.0)
    return n


@pytest.fixture
def sparse_storage_record(app: FastAPI, tmp_path: Path) -> PlotsClient:
    n = _sparse_storage_network()
    _status, condition = n.optimize(solver_name="highs", assign_all_duals=True)
    assert condition == "optimal", condition
    if "obj" in n.sub_networks.columns:
        n.sub_networks = n.sub_networks.drop(columns=["obj"])
    network_id = write_record_network(n, tmp_path)
    with new_session() as db:
        row = db.get(Network, network_id)
        record_path = Path(row.record_path)
    _drop_output_rows(record_path, "state_of_charge", "su0")
    return PlotsClient(TestClient(app), network_id)


def test_an_all_uncovered_nan_default_sum_member_reads_none_not_zero(
    sparse_storage_record: PlotsClient,
) -> None:
    """A3: `state_of_charge` sums (unit `MWh`, an extensive `"sum"` source)
    and its registry default is NaN. `su0` has every row dropped - nothing
    covered, nothing to fall back to - so it must read `None`, matching how
    the heatmap ranking already treats a member with nothing to rank. The
    buggy version read a spurious `0.0` instead: `covered_sum`'s own
    `fill_value=0.0` survived unmasked because the `"sum"` path never
    divides (unlike `"mean"`, which happens to land on `NaN` via a `0/0`
    division on this very same input).
    """
    body = sparse_storage_record.render(
        "attribute", component="StorageUnit", source="state_of_charge", over="member"
    )

    actual = dict(body["frame"]["rows"])
    assert actual["su0"] is None


# --- validation and error propagation ---------------------------------------


def test_a_categorical_source_is_422(app: FastAPI, tmp_path: Path) -> None:
    network_id = write_record_network(dispatch_network(), tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    res = plots.get("attribute", component="Generator", source="carrier")

    assert res.status_code == 422, res.text
    assert res.json()["detail"] == "categorical source 'carrier' cannot be plotted"


def test_an_unknown_source_is_404(app: FastAPI, tmp_path: Path) -> None:
    network_id = write_record_network(dispatch_network(), tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    res = plots.get("attribute", component="Bus", source="nonesuch")

    assert res.status_code == 404, res.text


def test_an_unknown_component_is_404(app: FastAPI, tmp_path: Path) -> None:
    network_id = write_record_network(dispatch_network(), tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    res = plots.get("attribute", component="NoSuchType", source="p_nom")

    assert res.status_code == 404, res.text


def _remove_output_files(record_path: Path, attributes: list[str]) -> None:
    """Delete `outputs/<attribute>.parquet` for every name in `attributes`.

    `RecordSQL.outputs` reads straight off which files are present under
    `outputs/`, so dropping the `RESULT_OUTPUTS` ones (while leaving a
    genuinely present, non-`RESULT_OUTPUTS` numeric output, `mu_upper`,
    behind) reproduces the "record holds output data but reads as unsolved"
    shape `ResultsRequiredError` guards against - without inventing a record
    state pypsa itself could never actually produce.
    """
    for attribute in attributes:
        (record_path / "outputs" / f"{attribute}.parquet").unlink(missing_ok=True)


def test_an_output_source_unsolved_by_the_records_own_definition_is_422(
    app: FastAPI, tmp_path: Path
) -> None:
    n = _sparse_output_network()
    _status, condition = n.optimize(solver_name="highs", assign_all_duals=True)
    assert condition == "optimal", condition
    if "obj" in n.sub_networks.columns:
        n.sub_networks = n.sub_networks.drop(columns=["obj"])
    network_id = write_record_network(n, tmp_path)
    with new_session() as db:
        row = db.get(Network, network_id)
        record_path = Path(row.record_path)
    _remove_output_files(
        record_path,
        ["p", "p_balance", "p_activity", "p_nom_opt", "s_nom_opt", "e_nom_opt"],
    )
    plots = PlotsClient(TestClient(app), network_id)

    res = plots.get("attribute", component="Link", source="mu_upper", over="member")

    assert res.status_code == 422, res.text
    assert res.json()["detail"] == "The network has no optimization results"


def test_an_output_source_absent_from_an_unsolved_record_is_404(
    app: FastAPI, tmp_path: Path
) -> None:
    n = _sparse_output_network()
    network_id = write_record_network(n, tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    res = plots.get("attribute", component="Link", source="p0")

    assert res.status_code == 404, res.text


def test_discovery_reports_component_and_source_as_required(app: FastAPI) -> None:
    res = TestClient(app).get("/plots/kinds")

    assert res.status_code == 200, res.text
    attribute = next(k for k in res.json()["kinds"] if k["name"] == "attribute")
    fields = {field["name"]: field for field in attribute["params"]}
    assert fields["component"]["required"] is True
    assert fields["source"]["required"] is True


def test_discovery_still_reports_frame_defaults_for_attribute(app: FastAPI) -> None:
    """`component`/`source` have no default at all, so discovery's own
    no-argument probe (`service._discovery_probe`) cannot build a real
    `AttributeParams` - it must fall back without crashing the whole
    `/plots/kinds` response.
    """
    res = TestClient(app).get("/plots/kinds")

    assert res.status_code == 200, res.text
    attribute = next(k for k in res.json()["kinds"] if k["name"] == "attribute")
    assert attribute["frame_defaults"]["title"] == "Attribute"


def test_empty_params_is_422_naming_component_and_source(
    app: FastAPI, tmp_path: Path
) -> None:
    network_id = write_record_network(dispatch_network(), tmp_path)
    client = TestClient(app)

    res = client.post(
        "/plots/render",
        json={"kind": "attribute", "network_id": str(network_id), "params": {}},
    )

    assert res.status_code == 422, res.text
    detail = res.json()["detail"]
    assert "component" in detail
    assert "source" in detail


def test_an_explicitly_blank_component_is_422_not_404(
    app: FastAPI, tmp_path: Path
) -> None:
    network_id = write_record_network(dispatch_network(), tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    res = plots.get("attribute", component="", source="p_nom")

    assert res.status_code == 422, res.text
    assert "component" in res.json()["detail"]


def test_incompatible_chart_and_over_is_422(app: FastAPI, tmp_path: Path) -> None:
    network_id = write_record_network(dispatch_network(), tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    res = plots.get(
        "attribute", component="Link", source="p_nom", over="member", chart="line"
    )

    assert res.status_code == 422, res.text
    assert res.json()["detail"] == "Invalid parameters for plot 'attribute': chart"


def test_option_has_no_title(app: FastAPI, tmp_path: Path) -> None:
    network_id = write_record_network(dispatch_network(), tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    body = plots.render("attribute", component="Link", source="p_nom", over="member")

    assert "title" not in body["option"]


def test_a_power_source_means_over_the_generators_weighted_horizon(
    app: FastAPI, tmp_path: Path
) -> None:
    network = solved(with_weightings(dispatch_network()))
    plots = PlotsClient(TestClient(app), write_record_network(network, tmp_path))

    body = plots.render("attribute", component="Generator", source="p")

    generators = network.snapshot_weightings["generators"]
    expected = (network.generators_t.p["wind1"] * generators).sum() / generators.sum()
    actual = dict(body["frame"]["rows"])
    assert actual["wind1"] == pytest.approx(float(expected), abs=1e-6)
    assert actual["wind1"] != pytest.approx(
        float(network.generators_t.p["wind1"].mean()), abs=1e-6
    )
