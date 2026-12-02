"""The compare source at the render seam: each form's frame, encoding and row
order, the relative modes, the notes and the payload fields.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import ChartPayload, CompareChart
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.registry import (
    SOURCES,
    binding_of,
    render_definition,
)
from pypsa_app.backend.services.charts.render import chart_lint
from pypsa_app.backend.services.charts.sectors import SECTORS
from pypsa_app.backend.services.charts.sources.compare import waterfall_crosses_zero
from pypsa_app.backend.workdir.record import convert_to_record
from tests.backend.services.charts.helpers import bound_over
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from tests.recordstats.fixtures import FixtureStore

pytestmark = group_of("scenarios")


def render(ids: Sequence[str], records: Sequence[Path], **fields: Any) -> ChartPayload:
    raw = {"source": "compare", "networks": list(ids), **fields}
    definition = parse_definition(CompareChart.model_validate(raw))
    return render_definition(
        definition, bound_over("records", dict(zip(ids, records, strict=True)))
    )


def frame(payload: ChartPayload) -> pd.DataFrame:
    data = payload.data
    return pd.DataFrame(data.rows, columns=data.columns)


def enc(payload: ChartPayload) -> dict[str, Any]:
    return payload.data.encoding.model_dump()


def test_the_source_is_registered_after_statistics() -> None:
    assert SOURCES["compare"].name == "compare"
    assert list(SOURCES)[:2] == ["statistics", "compare"]


def test_stacked_columns_encoding_and_order(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(f.networks, f.records, query={"metric": "system_cost"})
    out = frame(payload)
    assert list(out.columns) == ["network", "sector", "value"]
    assert enc(payload) == {
        "x": "network",
        "series": "sector",
        "time": False,
        "facet": None,
    }
    assert list(dict.fromkeys(out["network"])) == f.networks
    for _, part in out.groupby("network", sort=False):
        seen = [s for s in part["sector"] if s in SECTORS]
        assert seen == sorted(seen, key=SECTORS.index)
    assert payload.reference == f.networks[0]
    assert payload.ordinal is False
    assert payload.unit == "currency"


def test_by_none_drops_the_group_column(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(f.networks, f.records, query={"by": "none"})
    out = frame(payload)
    assert list(out.columns) == ["network", "value"]
    assert enc(payload)["series"] is None
    assert list(out["network"]) == f.networks


def test_cost_type_splits_into_capital_and_operational(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(f.networks, f.records, query={"by": "cost_type"})
    out = frame(payload)
    assert set(out["cost_type"]) == {"capital", "operational"}
    whole = frame(render(f.networks, f.records, query={"by": "none"}))
    summed = out.groupby("network", sort=False)["value"].sum()
    assert summed.to_numpy() == pytest.approx(whole["value"].to_numpy(), rel=1e-6)


def test_sector_filter_keeps_those_rows(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(f.networks, f.records, query={"sector": ["Heat", "Hydrogen"]})
    assert set(frame(payload)["sector"]) == {"Heat", "Hydrogen"}


def test_share_sums_to_one_hundred_per_member(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(f.networks, f.records, query={"relative": "share"})
    out = frame(payload)
    assert payload.unit == "%"
    totals = out.groupby("network")["value"].sum()
    assert totals.to_numpy() == pytest.approx([100.0] * len(f.networks))
    assert out["value"].max() <= 100


def test_share_drops_negative_rows_with_a_note(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(
        f.networks,
        f.records,
        query={"metric": "energy_balance", "bus_carrier": "AC", "relative": "share"},
    )
    out = frame(payload)
    assert (out["value"] >= 0).all()
    assert any("negative rows dropped" in n for n in payload.notes)
    assert out.groupby("network")["value"].sum().to_numpy() == pytest.approx(100.0)


def test_delta_change_against_the_first_member(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(f.networks, f.records, form="delta")
    out = frame(payload)
    assert list(out.columns) == ["network", "sector", "value", "change"]
    assert f.networks[0] not in set(out["network"])
    assert list(dict.fromkeys(out["network"])) == f.networks[1:]
    base = frame(render(f.networks, f.records)).set_index(["network", "sector"])[
        "value"
    ]
    for row in out.itertuples():
        ref = base.get((f.networks[0], row.sector), 0.0)
        assert row.change == pytest.approx(row.value - ref)


def test_delta_against_an_explicit_reference(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    last = f.networks[-1]
    payload = render(f.networks, f.records, form="delta", query={"reference": last})
    out = frame(payload)
    assert last not in set(out["network"])
    assert payload.reference == last
    base = frame(render(f.networks, f.records)).set_index(["network", "sector"])[
        "value"
    ]
    for row in out.itertuples():
        assert row.change == pytest.approx(
            row.value - base.get((last, row.sector), 0.0)
        )


def test_percent_change_is_taken_of_the_reference_net_total(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("scenarios")
    absolute = frame(render(f.networks, f.records, form="delta"))
    payload = render(
        f.networks, f.records, form="delta", query={"relative": "percent_change"}
    )
    out = frame(payload)
    total = frame(render(f.networks, f.records, query={"by": "none"})).iloc[0]["value"]
    assert payload.unit == "%"
    assert out["change"].to_numpy() == pytest.approx(
        absolute["change"].to_numpy() / abs(total) * 100
    )


def test_two_member_waterfall_changes_sum_to_the_totals_difference(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    query = {"by": "carrier", "relative": "change"}
    payload = render(f.networks, f.records, form="delta", query=query)
    out = frame(payload)
    totals = frame(render(f.networks, f.records, query={"by": "none"}))["value"]
    assert out["change"].sum() == pytest.approx(totals.iloc[1] - totals.iloc[0])
    assert list(out["change"].abs()) == sorted(out["change"].abs(), reverse=True)
    assert "the bridge would cross zero; drawn as stacked change" not in payload.notes


def test_a_bridge_that_crosses_zero_is_noted(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("comparison")
    query = {
        "metric": "energy_balance",
        "bus_carrier": "AC",
        "by": "carrier",
        "carrier": ["load", "wind"],
        "relative": "change",
        "reference": f.networks[1],
    }
    payload = render(f.networks, f.records, form="delta", query=query)
    out = frame(payload)
    start = out["value"].sum() - out["change"].sum()
    steps = sorted(out["change"], key=abs, reverse=True)
    assert waterfall_crosses_zero(start, steps)
    assert "the bridge would cross zero; drawn as stacked change" in payload.notes
    faceted = render(
        f.networks, f.records, form="delta", facet="bus_carrier", query=query
    )
    assert "the bridge would cross zero; drawn as stacked change" not in faceted.notes
    assert list(frame(faceted)["carrier"]) == ["load", "wind"]  # group order kept


@pytest.mark.parametrize(
    ("start", "steps", "crosses"),
    [
        (10.0, [-4.0, -4.0], False),
        (10.0, [-4.0, -8.0], True),
        (-1.0, [5.0], True),
        (0.0, [3.0, -3.0], False),
        (5.0, [-5.0, -5.0], True),
        (5.0, [-5.0, 5.0], False),
    ],
)
def test_waterfall_crosses_zero(
    start: float, steps: list[float], *, crosses: bool
) -> None:
    assert waterfall_crosses_zero(start, steps) is crosses


def test_dots_are_sorted_by_the_reference(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(f.networks, f.records, form="dots")
    out = frame(payload)
    assert list(out.columns) == ["network", "sector", "value"]
    assert enc(payload) == {
        "x": "sector",
        "series": "network",
        "time": False,
        "facet": None,
    }
    ref = out[out["network"] == f.networks[0]]
    assert list(ref["value"]) == sorted(ref["value"], reverse=True)
    assert list(dict.fromkeys(out["sector"])) == list(ref["sector"])
    assert set(out["network"]) == set(f.networks)


def test_dots_omit_the_reference_in_change_mode(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    out = frame(
        render(f.networks, f.records, form="dots", query={"relative": "change"})
    )
    assert f.networks[0] not in set(out["network"])
    assert "change" in out.columns
    first = out[out["network"] == f.networks[1]]
    assert list(first["change"]) == sorted(first["change"], reverse=True)


def test_a_member_without_the_bus_carrier_is_noted(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    payload = render(f.networks, f.records, query={"bus_carrier": "heat"})
    assert frame(payload).empty
    assert [f"{n} has no heat" for n in f.networks] == payload.notes


def test_a_member_that_books_no_emissions_is_noted(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(
        f.networks,
        f.records,
        query={"metric": "emissions", "by": "carrier", "carrier": "onwind"},
    )
    assert frame(payload).empty
    own = [n for n in payload.notes if n.endswith("books no emissions")]
    assert own == [f"{n} books no emissions" for n in f.networks]


def _stamped(
    store: FixtureStore, tmp_path: Path, codes: list[str | None]
) -> tuple[list[str], list[Path]]:
    members = store.get("comparison").members[: len(codes)]
    records: list[Path] = []
    for i, (member, code) in enumerate(zip(members, codes, strict=True)):
        source = tmp_path / f"{i}.nc"
        member.network.export_to_netcdf(source)
        dest = tmp_path / f"{i}.record"
        convert_to_record(
            source,
            dest,
            staging_root=tmp_path / "staging",
            origin="converted",
            source_path=None,
            run_id=None,
            display_name=source.name,
            replace=True,
            currency=code,
        )
        records.append(dest)
    return [m.id for m in members], records


def test_mixed_currency_stamps_are_refused(
    stats_fixtures: FixtureStore, tmp_path: Path
) -> None:
    ids, records = _stamped(stats_fixtures, tmp_path, ["EUR", "USD"])
    with pytest.raises(UnprocessableError, match="EUR and USD"):
        render(ids, records, query={"metric": "capex"})


def test_matching_currency_stamps_letter_the_unit(
    stats_fixtures: FixtureStore, tmp_path: Path
) -> None:
    ids, records = _stamped(stats_fixtures, tmp_path, ["EUR", "EUR"])
    assert render(ids, records, query={"metric": "capex"}).unit == "EUR"


def test_ordinal_follows_the_horizons(stats_fixtures: FixtureStore) -> None:
    pathway = stats_fixtures.get("pathway")
    rising = render(pathway.networks, pathway.records)
    assert rising.ordinal is True
    assert rising.reference == pathway.networks[0]
    assert render(pathway.networks[::-1], pathway.records[::-1]).ordinal is False
    scenarios = stats_fixtures.get("scenarios")
    assert render(scenarios.networks, scenarios.records).ordinal is False


def test_facet_by_horizon_needs_a_horizon_on_every_member(
    stats_fixtures: FixtureStore,
) -> None:
    pathway = stats_fixtures.get("pathway")
    payload = render(pathway.networks, pathway.records, facet="horizon")
    assert set(frame(payload)["horizon"]) == {"2030", "2040", "2050"}
    assert enc(payload)["facet"] == "horizon"
    scenarios = stats_fixtures.get("scenarios")
    with pytest.raises(UnprocessableError, match="horizon"):
        render(scenarios.networks, scenarios.records, facet="horizon")


def test_a_faceted_two_member_delta_is_not_bridged(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    payload = render(
        f.networks,
        f.records,
        form="delta",
        facet="bus_carrier",
        query={"by": "carrier", "relative": "change"},
    )
    assert enc(payload)["facet"] == "bus_carrier"
    assert not any("bridge" in note for note in payload.notes)


def test_fold_keeps_a_carrier_that_is_large_in_one_member_only(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("scenarios")
    query = {"by": "carrier"}
    full = frame(render(f.networks, f.records, query=query))
    per_member = full.pivot_table(index="carrier", columns="network", values="value")
    peaks = per_member.abs().max(axis=1).sort_values(ascending=False)
    keep = 3
    payload = render(f.networks, f.records, query=query, fold=keep)
    kept = set(frame(payload)["carrier"]) - {"Other"}
    assert kept == set(peaks.index[:keep])
    assert frame(payload)["carrier"].iloc[-1] == "Other"
    assert any("into Other" in n for n in payload.notes)


def test_fold_on_dots_drops_the_rest(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(
        f.networks, f.records, form="dots", query={"by": "carrier"}, fold=2
    )
    out = frame(payload)
    assert "Other" not in set(out["carrier"])
    assert out["carrier"].nunique() == 2
    assert any("dropped" in n for n in payload.notes)


def test_lines_duration_shape(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(
        f.networks,
        f.records,
        form="lines",
        query={"metric": "supply", "bus_carrier": "AC"},
    )
    out = frame(payload)
    assert list(out.columns) == ["network", "snapshot", "value"]
    assert enc(payload) == {
        "x": "snapshot",
        "series": "network",
        "time": True,
        "facet": None,
    }
    assert list(dict.fromkeys(out["network"])) == f.networks
    counts = out.groupby("network")["snapshot"].nunique()
    assert (counts == counts.iloc[0]).all()
    assert out.duplicated(["network", "snapshot"]).sum() == 0


def test_lines_monthly_shape_on_prices(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    payload = render(
        f.networks,
        f.records,
        form="lines",
        query={"metric": "prices", "bus_carrier": "AC", "curve": "monthly"},
    )
    out = frame(payload)
    assert list(out.columns) == ["network", "month", "value"]
    assert enc(payload) == {
        "x": "month",
        "series": "network",
        "time": False,
        "facet": None,
    }
    assert set(out["month"]) <= {
        "Jan",
        "Feb",
        "Mar",
        "Apr",
        "May",
        "Jun",
        "Jul",
        "Aug",
        "Sep",
        "Oct",
        "Nov",
        "Dec",
    }
    assert payload.unit == "currency / MWh"


def test_multi_period_member_defaults_to_its_last_period(
    stats_fixtures: FixtureStore,
) -> None:
    s = stats_fixtures.get("scenarios")
    mp = stats_fixtures.get("multi_period")
    ids = [s.networks[0], mp.networks[0]]
    records = [s.records[0], mp.records[0]]
    query = {"metric": "supply", "by": "none"}
    last = frame(render(ids, records, query=query))
    first = frame(render(ids, records, query={**query, "period": 2030}))
    assert last["value"].iloc[1] != pytest.approx(first["value"].iloc[1])
    assert last["value"].iloc[0] == pytest.approx(first["value"].iloc[0])
    with pytest.raises(UnprocessableError, match="2099"):
        render(ids, records, query={**query, "period": 2099})


def test_the_lint_names_the_members_the_reference_and_a_refused_form(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("scenarios")
    raw = {
        "source": "compare",
        "form": "delta",
        "networks": list(f.networks),
        "query": {"relative": "percent_change"},
    }
    definition = parse_definition(raw)
    payload = render_definition(
        definition, bound_over("records", dict(zip(f.networks, f.records, strict=True)))
    )
    lint = chart_lint(definition, payload)
    [note] = [n for n in lint.notes if n.startswith("compare: ")]
    prefix = f"compare: {len(f.networks)} members, reference {f.networks[0]}; "
    assert note.startswith(prefix)
    assert "stacked (relative" in note


@pytest.mark.parametrize("field", ["window", "carrier", "bus_carrier", "by", "storage"])
def test_the_scorecard_refuses_a_query_it_ignores(
    stats_fixtures: FixtureStore, field: str
) -> None:
    f = stats_fixtures.get("scenarios")
    value = {"window": {"start": "2030-01-01", "end": "2030-01-02"}, "by": "carrier"}
    query = {field: value.get(field, True if field == "storage" else "AC")}
    with pytest.raises(UnprocessableError, match="reads fixed indicators"):
        render(f.networks, f.records, form="scorecard", query=query)


@pytest.mark.parametrize("name", list(SOURCES))
def test_binding_of_follows_the_source(name: str) -> None:
    definition: Any = SimpleNamespace(source=name)
    expected = "files" if name in {"grid", "geometry", "table"} else "records"
    assert binding_of(definition) == expected
