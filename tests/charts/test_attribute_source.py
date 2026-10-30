"""The `attribute` source against pandas on in-memory networks.

The typed reads behind it are covered by `tests/recordstats/test_reads.py`;
this file exercises the source's own reduction on top of them: member ranking
and `limit`, the horizon-wide aggregation, the heatmap shape and the refusals.
"""

from __future__ import annotations

import math
import uuid
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.errors import DomainError, UnprocessableError, recordstats_status
from pypsa_app.backend.services.charts.definition import FORMS
from pypsa_app.backend.services.charts.sources.attribute import (
    _step_typing,
    _zero_noise,
)
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import AttributeNotFoundError, RecordStatsError
from tests.charts.helpers import render_spec
from tests.helpers.networks import (
    dispatch_network,
    drop_record_rows,
    solved,
    with_weightings,
)

if TYPE_CHECKING:
    from pathlib import Path


def record(n: pypsa.Network, tmp_path: Path) -> Path:
    path = tmp_path / uuid.uuid4().hex
    write_network_record(n, path)
    return path


def render(path: Path, form: str | None = None, **query: Any) -> dict[str, Any]:
    return render_spec("attribute", query, [path], ["n"], form).model_dump()


def bar_values(body: dict[str, Any]) -> dict[str, float | None]:
    """`{member: value}` in drawn order, read off the single `total` series."""
    data = body["option"]["series"][0]["data"]
    return {d["name"]: d["value"] for d in data}


def line_values(body: dict[str, Any]) -> dict[str, float | None]:
    return dict(body["option"]["series"][0]["data"])


def solve(n: pypsa.Network) -> pypsa.Network:
    _status, condition = n.optimize(solver_name="highs", assign_all_duals=True)
    assert condition == "optimal", condition
    if "obj" in n.sub_networks.columns:
        n.sub_networks = n.sub_networks.drop(columns=["obj"])
    return n


def _null_row(
    path: Path, kind_dir: str, attribute: str, name: str, snapshot: object
) -> None:
    drop_record_rows(
        path / kind_dir / f"{attribute}.parquet",
        "entity = ? AND timestep = ?",
        [name, snapshot],
    )


def _drop_output_rows(path: Path, attribute: str, name: str) -> None:
    drop_record_rows(path / "outputs" / f"{attribute}.parquet", "entity = ?", [name])


def _three_week_network() -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=6, freq="3D"))
    return n


def _store_series(n: pypsa.Network) -> pypsa.Network:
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
    return n


def _store_network() -> pypsa.Network:
    """Two stores sharing `e_set`, an `MWh` (sum-rule) time-varying input."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=4, freq="h"))
    n.add("Carrier", ["AC", "hydrogen storage"])
    n.add("Bus", "b0", carrier="AC")
    for name, e_nom, values in (
        ("store_a", 100.0, [1.0, 2.0, 3.0, 4.0]),
        ("store_b", 50.0, [5.0, 5.0, 5.0, 5.0]),
    ):
        n.add(
            "Store",
            name,
            bus="b0",
            carrier="hydrogen storage",
            e_nom=e_nom,
            e_set=pd.Series(values, index=n.snapshots),
        )
    return n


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


def test_float_noise_snaps_to_zero_but_real_values_survive() -> None:
    noisy = pd.DataFrame({"value": [1e-13, -2e-13, None]})
    assert _zero_noise(noisy)["value"].dropna().tolist() == [0.0, 0.0]
    mixed = _zero_noise(pd.DataFrame({"value": [1000.0, 1e-9, 0.5]}))
    assert mixed["value"].tolist() == [1000.0, 0.0, 0.5]


def test_registered() -> None:
    assert set(FORMS["attribute"]) == {"bar", "line", "heatmap"}
    assert all(rule.max_networks == 1 for rule in FORMS["attribute"].values())


# --- form=bar, a static attribute ---------------------------------------


def test_static_member_values_match_the_component_frame(tmp_path: Path) -> None:
    n = dispatch_network()
    body = render(record(n, tmp_path), component="Link", attribute="p_nom")

    actual = bar_values(body)
    expected = n.links["p_nom"].to_dict()
    assert actual == pytest.approx(expected)
    assert set(actual) == set(expected)
    assert body["encoding"] == {"x": "member", "series": None, "time": False}
    # A single-series bar colours each member by its own colorKey.
    item = body["option"]["series"][0]["data"][0]
    assert item["colorKey"] == {"dimension": "member", "value": item["name"]}


def test_member_limit_truncates_to_the_top_members(tmp_path: Path) -> None:
    n = dispatch_network()
    body = render(record(n, tmp_path), component="Link", attribute="p_nom", limit=2)

    expected_top = n.links["p_nom"].abs().sort_values(ascending=False).index[:2]
    assert set(bar_values(body)) == set(expected_top)


# --- form=bar, time-varying sources aggregate over the whole horizon ----


def test_time_varying_member_values_aggregate_over_the_whole_horizon(
    tmp_path: Path,
) -> None:
    """`Link.p0` is `MW` (intensive): each member's value is its horizon mean."""
    n = solved(dispatch_network())
    body = render(record(n, tmp_path), component="Link", attribute="p0")

    for member, value in bar_values(body).items():
        assert value == pytest.approx(
            float(n.links_t.p0[member].mean()), rel=1e-9, abs=1e-9
        )


def test_member_mean_is_exact_across_uneven_weekly_buckets(tmp_path: Path) -> None:
    n = solved(
        dispatch_network(snapshots=pd.date_range("2024-01-01", periods=6, freq="3D"))
    )
    body = render(record(n, tmp_path), component="Link", attribute="p0")

    for member, value in bar_values(body).items():
        assert value == pytest.approx(
            float(n.links_t.p0[member].mean()), rel=1e-9, abs=1e-9
        )


def test_member_sum_is_exact_across_uneven_weekly_buckets(tmp_path: Path) -> None:
    n = _store_series(_three_week_network())
    body = render(record(n, tmp_path), component="Store", attribute="e_set")

    assert bar_values(body)["store_a"] == pytest.approx(
        float(n.stores_t.e_set["store_a"].sum()), rel=1e-9, abs=1e-9
    )


def test_member_mean_skips_a_single_null_snapshot(tmp_path: Path) -> None:
    """A NaN-default source's uncovered snapshot is skipped, not poisoned."""
    n = _three_week_network()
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
    solve(n)
    path = record(n, tmp_path)
    gap = n.snapshots[1]
    _null_row(path, "outputs", "mu_upper", "lk_ext", gap)

    body = render(path, component="Link", attribute="mu_upper")

    reference = n.links_t.mu_upper["lk_ext"].drop(index=gap)
    assert bar_values(body)["lk_ext"] == pytest.approx(
        float(reference.mean()), rel=1e-9, abs=1e-9
    )


def test_member_sum_skips_a_single_null_snapshot(tmp_path: Path) -> None:
    n = _store_series(_three_week_network())
    path = record(n, tmp_path)
    gap = n.snapshots[2]
    _null_row(path, "inputs", "e_set", "store_a", gap)

    body = render(path, component="Store", attribute="e_set")

    reference = n.get_switchable_as_dense("Store", "e_set")["store_a"].drop(index=gap)
    assert bar_values(body)["store_a"] == pytest.approx(
        float(reference.sum()), rel=1e-9, abs=1e-9
    )


def test_member_mean_uses_the_default_for_a_single_null_snapshot(
    tmp_path: Path,
) -> None:
    """`Link.p_max_pu` has a finite default (1.0): a gap falls back to it."""
    n = _three_week_network()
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
    path = record(n, tmp_path)
    gap = n.snapshots[2]
    _null_row(path, "inputs", "p_max_pu", "lk_series", gap)

    body = render(path, component="Link", attribute="p_max_pu")

    reference = n.get_switchable_as_dense("Link", "p_max_pu")["lk_series"].copy()
    reference.loc[gap] = 1.0
    assert bar_values(body)["lk_series"] == pytest.approx(
        float(reference.mean()), rel=1e-9, abs=1e-9
    )


def test_a_power_source_means_over_the_generators_weighted_horizon(
    tmp_path: Path,
) -> None:
    n = solved(with_weightings(dispatch_network()))
    body = render(record(n, tmp_path), component="Generator", attribute="p")

    weights = n.snapshot_weightings["generators"]
    expected = (n.generators_t.p["wind1"] * weights).sum() / weights.sum()
    actual = bar_values(body)["wind1"]
    assert actual == pytest.approx(float(expected), rel=1e-9, abs=1e-9)
    assert actual != pytest.approx(
        float(n.generators_t.p["wind1"].mean()), rel=1e-9, abs=1e-9
    )


# --- form=line, heatmap ---------------------------------------------------------------


def test_time_line_of_a_mean_rule_input_matches_the_switchable_frame(
    tmp_path: Path,
) -> None:
    n = dispatch_network()
    body = render(
        record(n, tmp_path),
        component="Load",
        attribute="p_set",
        form="line",
        step="snapshot",
    )

    reference = n.get_switchable_as_dense("Load", "p_set").mean(axis=1)
    reference.index = [ts.isoformat() for ts in reference.index]
    actual = line_values(body)
    assert len(actual) == len(reference)
    for step, value in reference.items():
        assert actual[step] == pytest.approx(float(value), rel=1e-9, abs=1e-9)
    assert body["encoding"] == {"x": "step", "series": None, "time": True}


def test_time_line_of_a_sum_rule_input_matches_the_switchable_frame(
    tmp_path: Path,
) -> None:
    n = _store_network()
    body = render(
        record(n, tmp_path),
        component="Store",
        attribute="e_set",
        form="line",
        step="snapshot",
    )

    reference = n.get_switchable_as_dense("Store", "e_set").sum(axis=1)
    reference.index = [ts.isoformat() for ts in reference.index]
    actual = line_values(body)
    for step, value in reference.items():
        assert actual[step] == pytest.approx(float(value), rel=1e-9, abs=1e-9)


def test_automatic_step_gives_per_snapshot_buckets_on_a_short_horizon(
    tmp_path: Path,
) -> None:
    body = render(
        record(dispatch_network(), tmp_path),
        component="Load",
        attribute="p_set",
        form="line",
    )

    assert len(body["option"]["series"][0]["data"]) == 6


def test_integer_snapshot_axis_without_step_gives_one_point_per_snapshot(
    tmp_path: Path,
) -> None:
    path = record(dispatch_network(snapshots=pd.RangeIndex(6)), tmp_path)

    varying = render(path, "line", component="Load", attribute="p_set")
    static = render(path, "line", component="Generator", attribute="p_nom")

    assert len(varying["option"]["series"][0]["data"]) == 6
    assert len(static["option"]["series"][0]["data"]) == 6


def test_heatmap_carries_every_kept_member_at_every_step(tmp_path: Path) -> None:
    n = _store_network()
    body = render(
        record(n, tmp_path),
        component="Store",
        attribute="e_set",
        form="heatmap",
        step="snapshot",
        limit=2,
    )

    option = body["option"]
    steps = option["xAxis"]["data"]
    members = option["yAxis"]["data"]
    assert len(steps) == 4
    assert sorted(members) == ["store_a", "store_b"]
    cells = option["series"][0]["data"]
    assert len(cells) == len(steps) * len(members)

    dense = n.get_switchable_as_dense("Store", "e_set")
    for x, y, value in cells:
        assert value == pytest.approx(
            float(dense.loc[pd.Timestamp(steps[x]), members[y]]), rel=1e-9, abs=1e-9
        )
    assert body["encoding"] == {"x": "step", "series": "member", "time": True}


# --- sparse outputs ----------------------------------------------------------


@pytest.fixture
def sparse_output_record(tmp_path: Path) -> Path:
    path = record(solve(_sparse_output_network()), tmp_path)
    _drop_output_rows(path, "mu_upper", "lk_plain")
    return path


def test_a_member_missing_its_output_row_falls_back_to_the_registry_default(
    sparse_output_record: Path,
) -> None:
    """`Link.mu_upper` defaults to NaN, so the stripped member has no value."""
    actual = bar_values(
        render(sparse_output_record, component="Link", attribute="mu_upper")
    )

    assert actual["lk_plain"] is None
    assert actual["lk_ext"] is not None


def test_heatmap_omits_missing_cells_and_keeps_visualmap_finite(
    sparse_output_record: Path,
) -> None:
    body = render(
        sparse_output_record,
        component="Link",
        attribute="mu_upper",
        form="heatmap",
        limit=2,
    )

    option = body["option"]
    assert "lk_plain" in option["yAxis"]["data"]
    assert "lk_ext" in option["yAxis"]["data"]
    cells = option["series"][0]["data"]
    assert len(cells) == len(option["xAxis"]["data"])  # only lk_ext's cells
    assert all(v is not None for _, _, v in cells)
    visual_map = option["visualMap"]
    assert not math.isnan(visual_map["min"])
    assert not math.isnan(visual_map["max"])


def test_an_all_uncovered_nan_default_sum_member_reads_none_not_zero(
    tmp_path: Path,
) -> None:
    """`state_of_charge` sums (MWh) with a NaN default: nothing covered is None."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "gas", "battery"])
    n.add("Bus", "b0", carrier="AC")
    n.add("Generator", "g0", bus="b0", p_nom=50.0, marginal_cost=1.0, carrier="gas")
    n.add("StorageUnit", ["su0", "su1"], bus="b0", carrier="battery", p_nom=10.0)
    n.add("Load", "load0", bus="b0", p_set=20.0)
    path = record(solve(n), tmp_path)
    _drop_output_rows(path, "state_of_charge", "su0")

    body = render(path, component="StorageUnit", attribute="state_of_charge")

    assert bar_values(body)["su0"] is None


# --- validation and refusals -------------------------------------------------


def test_a_categorical_attribute_is_refused(tmp_path: Path) -> None:
    path = record(dispatch_network(), tmp_path)

    with pytest.raises(UnprocessableError, match="categorical attribute 'carrier'"):
        render(path, component="Generator", attribute="carrier")


@pytest.mark.parametrize(
    ("component", "attribute"), [("Bus", "nonesuch"), ("NoSuchType", "p_nom")]
)
def test_an_unknown_component_or_attribute_is_a_domain_error(
    tmp_path: Path, component: str, attribute: str
) -> None:
    path = record(dispatch_network(), tmp_path)

    with pytest.raises((DomainError, RecordStatsError)) as err:
        render(path, component=component, attribute=attribute)
    exc = err.value
    status = (
        exc.status_code if isinstance(exc, DomainError) else recordstats_status(exc)
    )
    assert status == 404


def test_an_output_attribute_of_an_unsolved_record_is_refused(tmp_path: Path) -> None:
    path = record(solve(_sparse_output_network()), tmp_path)
    for attribute in (
        "p",
        "p_balance",
        "p_activity",
        "p_nom_opt",
        "s_nom_opt",
        "e_nom_opt",
    ):
        (path / "outputs" / f"{attribute}.parquet").unlink(missing_ok=True)

    with pytest.raises(UnprocessableError, match="optimization result"):
        render(path, component="Link", attribute="mu_upper")


def test_an_output_attribute_absent_from_an_unsolved_record_is_404(
    tmp_path: Path,
) -> None:
    path = record(_sparse_output_network(), tmp_path)

    with pytest.raises(AttributeNotFoundError) as err:
        render(path, component="Link", attribute="p0")
    assert recordstats_status(err.value) == 404


def test_empty_params_name_component_and_attribute(tmp_path: Path) -> None:
    path = record(dispatch_network(), tmp_path)

    with pytest.raises(UnprocessableError) as err:
        render(path)
    assert "component" in str(err.value)
    assert "attribute" in str(err.value)


def test_a_blank_component_is_refused_by_validation(tmp_path: Path) -> None:
    path = record(dispatch_network(), tmp_path)

    with pytest.raises(UnprocessableError, match="component"):
        render(path, component="", attribute="p_nom")


def test_over_and_chart_are_no_longer_query_fields(tmp_path: Path) -> None:
    path = record(dispatch_network(), tmp_path)

    for extra in ({"over": "time"}, {"chart": "line"}):
        with pytest.raises(UnprocessableError, match="Extra inputs"):
            render(path, component="Link", attribute="p_nom", **extra)


def test_the_form_decides_members_or_time(tmp_path: Path) -> None:
    path = record(dispatch_network(), tmp_path)

    bar = render(path, "bar", component="Load", attribute="p_set")
    line = render(path, "line", component="Load", attribute="p_set", step="snapshot")

    assert bar["encoding"]["x"] == "member"
    assert line["encoding"] == {"x": "step", "series": None, "time": True}
    assert line["option"]["series"][0]["type"] == "line"
    assert bar["data"]["columns"] == ["member", "value"]
    assert line["data"]["columns"] == ["step", "value"]


def test_option_has_no_title(tmp_path: Path) -> None:
    body = render(
        record(dispatch_network(), tmp_path), component="Link", attribute="p_nom"
    )

    assert "title" not in body["option"]


def test_heatmap_orders_x_by_given_steps_not_first_appearance() -> None:
    from pypsa_app.backend.schemas.charts import Encoding
    from pypsa_app.backend.services.charts.compilers.heatmap import heatmap

    # the first series misses "a" and "b", so first appearance would read c, a, b
    frame = pd.DataFrame(
        {
            "step": ["c", "a", "b", "c"],
            "member": ["m1", "m2", "m2", "m2"],
            "value": [1.0, 2.0, 3.0, 4.0],
        }
    )
    drawn = heatmap(
        frame, Encoding(x="step", series="member"), None, steps=["a", "b", "c"]
    )
    assert drawn.option["xAxis"]["data"] == ["a", "b", "c"]
    cells = {tuple(c[:2]): c[2] for c in drawn.option["series"][0]["data"]}
    assert cells[(2, 0)] == 1.0
    assert cells[(0, 1)] == 2.0


def test_step_typing_follows_the_full_order_not_the_frame_subset() -> None:
    order = ["1", "2", "total"]
    typed = _step_typing(order, is_datetime=False)
    # a frame holding only the numeric-looking steps stays strings, like the order
    assert typed(pd.Series(["1", "2"])).tolist() == ["1", "2"]
    assert typed(pd.Series(order)).tolist() == order
    numeric = _step_typing(["1", "2"], is_datetime=False)
    assert numeric(pd.Series(["2"])).tolist() == [2]
