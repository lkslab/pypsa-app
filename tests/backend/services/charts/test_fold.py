"""`fold` keeps the top n series by absolute total and sums the rest into Other."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.charts.encoding import fold_series
from tests.backend.services.charts.helpers import render_payload
from tests.recordstats.fixtures import group_of
from tests.recordstats.networks import timed_network, write_record_dir

if TYPE_CHECKING:
    from pathlib import Path

    from tests.recordstats.fixtures import FixtureStore

pytestmark = group_of("model_energy")

BALANCE: dict[str, Any] = {
    "metric": "energy_balance",
    "groupby": ["bus_carrier", "carrier"],
}


def _series(payload: dict[str, Any]) -> set[str]:
    data = payload["data"]
    at = data["columns"].index(data["encoding"]["series"])
    return {row[at] for row in data["rows"]}


def test_fold_unit() -> None:
    frame = pd.DataFrame(
        {
            "carrier": ["a", "b", "c", "d", "a", "b", "c", "d"],
            "bus": ["x"] * 4 + ["y"] * 4,
            "value": [10.0, -8.0, 1.0, 2.0, 10.0, -8.0, 1.0, 2.0],
        }
    )
    out, note = fold_series(frame, "carrier", 2)
    assert note == "folded 2 carrier values into Other"
    assert set(out["carrier"]) == {"a", "b", "Other"}
    other = out[out["carrier"] == "Other"].set_index("bus")["value"]
    assert other.to_dict() == {"x": 3.0, "y": 3.0}


def test_rank_within_keeps_a_group_that_is_large_in_one_member() -> None:
    frame = pd.DataFrame(
        {
            "network": ["m1"] * 3 + ["m2"] * 3,
            "carrier": ["a", "b", "c"] * 2,
            "value": [10.0, 9.0, 1.0, 10.0, 9.0, 8.0],
        }
    )
    # by the frame total, c (9) ranks below a (20) and b (18); by the largest
    # value inside any member it is 8 against 10 and 9, so it is still last
    out, _ = fold_series(frame, "carrier", 2, rank_within="network")
    assert set(out["carrier"]) == {"a", "b", "Other"}
    wide = frame.assign(value=[1.0, 1.0, 1.0, 1.0, 1.0, 50.0])
    out, note = fold_series(wide, "carrier", 1, rank_within="network")
    assert set(out["carrier"]) == {"c", "Other"}
    assert note == "folded 2 carrier values into Other"
    assert out["carrier"].iloc[-1] == "Other"


def test_drop_rest_drops_instead_of_summing() -> None:
    frame = pd.DataFrame(
        {
            "network": ["m1"] * 3,
            "carrier": ["a", "b", "c"],
            "value": [10.0, 9.0, 1.0],
        }
    )
    out, note = fold_series(frame, "carrier", 2, rank_within="network", drop_rest=True)
    assert list(out["carrier"]) == ["a", "b"]
    assert note is not None
    assert "dropped" in note


def test_fold_noop_when_within_keep() -> None:
    frame = pd.DataFrame({"carrier": ["a", "b"], "value": [1.0, 2.0]})
    out, note = fold_series(frame, "carrier", 2)
    assert note is None
    assert out.equals(frame)


def test_fold_makes_sector_coupled_balance_render(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("model_energy")
    unfolded = render_payload("statistics", BALANCE, f.records, f.networks)
    assert len(_series(unfolded.model_dump())) > 4
    payload = render_payload(
        "statistics", BALANCE, f.records, f.networks, fold=3
    ).model_dump()
    assert len(_series(payload)) <= 4
    assert "Other" in _series(payload)
    assert any(
        n.startswith("folded ") and n.endswith("into Other") for n in payload["notes"]
    )
    assert "Other" not in payload["carriers"]


def test_fold_without_series_folds_x(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("model_energy")
    query = {"metric": "energy_balance", "groupby": ["carrier"]}
    payload = render_payload(
        "statistics", query, f.records, f.networks, form="bar", fold=2
    ).model_dump()
    data = payload["data"]
    assert data["encoding"]["series"] is None
    at = data["columns"].index(data["encoding"]["x"])
    assert len({row[at] for row in data["rows"]}) == 3
    assert any("into Other" in n for n in payload["notes"])


def test_fold_larger_than_series_count_is_a_noop(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("model_energy")
    query = {"metric": "energy_balance", "groupby": ["carrier"]}
    payload = render_payload(
        "statistics", query, f.records, f.networks, fold=20
    ).model_dump()
    assert "Other" not in {r[0] for r in payload["data"]["rows"]}
    assert not any("into Other" in n for n in payload["notes"])


def test_fold_on_prices_is_refused(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("model_energy")
    query = {"metric": "prices", "groupby": ["bus_carrier"]}
    with pytest.raises(UnprocessableError, match="prices cannot be folded"):
        render_payload("statistics", query, f.records, f.networks, fold=2)


@pytest.mark.parametrize(
    ("fold", "styled"), [(None, {"Other", "wind", "solar"}), (2, {"wind", "solar"})]
)
def test_other_is_styled_only_when_not_synthetic(
    tmp_path: Path, fold: int | None, styled: set[str]
) -> None:
    """A real `Other` carrier keeps its style unless `fold` created the label."""
    n = timed_network()
    n.add(
        "Carrier", ["Other", "wind", "solar"], color=["#111111", "#222222", "#333333"]
    )
    n.add("Bus", "b")
    for carrier, p_nom in (("Other", 1.0), ("wind", 30.0), ("solar", 20.0)):
        n.add("Generator", f"g-{carrier}", bus="b", carrier=carrier, p_nom=p_nom)
    record = tmp_path / "record"
    write_record_dir(n, record)
    query = {"metric": "installed_capacity", "groupby": ["carrier"]}
    payload = render_payload(
        "statistics", query, [record], ["n"], form="bar", fold=fold
    )
    assert set(payload.carriers) == styled
