"""The weighting, period, scenario and meta views and the typed accessor."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import duckdb
import pandas as pd
import pypsa
import pytest

from recordstats.cache import open_record
from recordstats.errors import CorruptRecordError
from recordstats.views import PeriodWeighting, RecordMeta, ScenarioWeight
from tests.recordstats.networks import (
    example_network,
    exportable,
    solved,
    write_record_dir,
)
from tests.support.networks import two_period_network

if TYPE_CHECKING:
    from pathlib import Path


def _record(n: pypsa.Network, tmp_path: Path) -> Path:
    dest = tmp_path / "rec"
    write_record_dir(n, dest)
    return dest


def _plain(snapshots: pd.Index | None = None) -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(
        pd.date_range("2024-01-01", periods=3, freq="h")
        if snapshots is None
        else snapshots
    )
    n.add("Bus", "b")
    n.add("Generator", "g", bus="b", p_nom=1.0)
    return n


def _multi_period() -> pypsa.Network:
    hours = pd.date_range("2024-01-01", periods=2, freq="h")
    n = _plain(pd.MultiIndex.from_product([[2020, 2030], hours]))
    n.investment_periods = [2020, 2030]
    n.generators.loc["g", ["build_year", "lifetime"]] = [2020, 20]
    return n


def test_snapshot_weightings_per_column_and_exact(tmp_path: Path) -> None:
    n = _plain()
    n.snapshot_weightings["objective"] = [1.0, 2.0, 3.0]
    n.snapshot_weightings["generators"] = [4.0, 5.0, 6.0]
    n.snapshot_weightings["stores"] = [0.5, 0.25, 0.125]
    path = _record(n, tmp_path)

    with open_record(path) as reader:
        df = reader.query(
            f'SELECT * FROM "{reader.snapshot_weightings}" ORDER BY snapshot'
        )

    assert list(df.columns) == [
        "period",
        "snapshot",
        "objective",
        "generators",
        "stores",
    ]
    assert df["period"].isna().all()
    assert df["objective"].tolist() == [1.0, 2.0, 3.0]
    assert df["generators"].tolist() == [4.0, 5.0, 6.0]
    assert df["stores"].tolist() == [0.5, 0.25, 0.125]


def test_two_period_network_yields_its_periods(tmp_path: Path) -> None:
    n = _multi_period()
    n.investment_period_weightings["objective"] = [0.5, 0.25]
    n.investment_period_weightings["years"] = [10.0, 5.0]
    path = _record(n, tmp_path)

    with open_record(path) as reader:
        meta = reader.meta
        periods = reader.query(
            f'SELECT * FROM "{reader.period_weightings}" ORDER BY period'
        )
        snaps = reader.query(
            f'SELECT period, snapshot FROM "{reader.snapshot_weightings}" '
            "ORDER BY period, snapshot"
        )
        row = reader.query(f'SELECT * FROM "{reader.network_meta}"').iloc[0]

    assert meta.multi_period is True
    assert meta.periods == (
        PeriodWeighting(period=2020, objective=0.5, years=10.0),
        PeriodWeighting(period=2030, objective=0.25, years=5.0),
    )
    assert periods["period"].tolist() == [2020, 2030]
    assert periods["years"].tolist() == [10.0, 5.0]
    assert snaps["period"].tolist() == [2020, 2020, 2030, 2030]
    assert bool(row["multi_period"]) is True
    assert row["period_count"] == 2


def test_stochastic_example_yields_scenarios(tmp_path: Path) -> None:
    n = exportable(example_network("stochastic_network"))
    path = _record(n, tmp_path)

    with open_record(path) as reader:
        meta = reader.meta
        df = reader.query(
            f'SELECT * FROM "{reader.scenario_weightings}" ORDER BY scenario'
        )
        row = reader.query(f'SELECT * FROM "{reader.network_meta}"').iloc[0]

    assert meta.stochastic is True
    assert meta.scenarios == (
        ScenarioWeight("high", pytest.approx(0.3)),
        ScenarioWeight("low", pytest.approx(0.4)),
        ScenarioWeight("med", pytest.approx(0.3)),
    )
    assert df["scenario"].tolist() == ["high", "low", "med"]
    assert df["weight"].tolist() == pytest.approx([0.3, 0.4, 0.3])
    assert row["scenario_count"] == 3


def test_solved_network_carries_objective_and_constant(tmp_path: Path) -> None:
    n = _plain()
    n._objective = 12.5
    n._objective_constant = 3.0
    path = _record(n, tmp_path)

    with open_record(path) as reader:
        meta = reader.meta
        row = reader.query(f'SELECT * FROM "{reader.network_meta}"').iloc[0]

    assert meta.solved is True
    assert (meta.objective, meta.objective_constant) == (12.5, 3.0)
    assert bool(row["solved"]) is True
    assert row["objective"] == 12.5
    assert row["objective_constant"] == 3.0


def test_unsolved_network_is_null(tmp_path: Path) -> None:
    path = _record(_plain(), tmp_path)

    with open_record(path) as reader:
        meta = reader.meta
        row = reader.query(f'SELECT * FROM "{reader.network_meta}"').iloc[0]

    assert meta.solved is False
    assert meta.objective is None
    assert meta.objective_constant is None
    assert bool(row["solved"]) is False
    assert pd.isna(row["objective"])
    assert pd.isna(row["objective_constant"])


def test_single_period_deterministic_has_empty_axes(tmp_path: Path) -> None:
    path = _record(_plain(), tmp_path)

    with open_record(path) as reader:
        meta = reader.meta
        periods = reader.query(f'SELECT * FROM "{reader.period_weightings}"')
        scenarios = reader.query(f'SELECT * FROM "{reader.scenario_weightings}"')
        row = reader.query(f'SELECT * FROM "{reader.network_meta}"').iloc[0]

    assert meta == RecordMeta(
        objective=None,
        objective_constant=None,
        periods=(),
        scenarios=(),
        multi_period=False,
    )
    assert meta.stochastic is False
    assert list(periods.columns) == ["period", "objective", "years"]
    assert list(scenarios.columns) == ["scenario", "weight"]
    assert periods.empty
    assert scenarios.empty
    assert row["period_count"] == 0
    assert row["scenario_count"] == 0
    assert bool(row["multi_period"]) is False


def test_network_metadata_yields_one_row_per_top_level_key(tmp_path: Path) -> None:
    n = _plain()
    n.meta = {
        "scalar": 1.5,
        "countries": ["DE", "FR"],
        "run": {"clustering": {"n_clusters": 37}},
    }
    path = _record(n, tmp_path)

    with open_record(path) as reader:
        rows = reader.query(
            f'SELECT key, value FROM "{reader.network_metadata}" ORDER BY key'
        )
        nested = reader.query(
            "SELECT CAST(json_extract(value, '$.clustering.n_clusters') AS INTEGER) "
            f"AS n FROM \"{reader.network_metadata}\" WHERE key = 'run'"
        )

    assert rows["key"].tolist() == ["countries", "run", "scalar"]
    assert [json.loads(v) for v in rows["value"]] == [
        ["DE", "FR"],
        {"clustering": {"n_clusters": 37}},
        1.5,
    ]
    assert nested["n"].tolist() == [37]


def test_empty_meta_yields_the_view_with_zero_rows(tmp_path: Path) -> None:
    path = _record(_plain(), tmp_path)

    with open_record(path) as reader:
        df = reader.query(f'SELECT * FROM "{reader.network_metadata}"')

    assert list(df.columns) == ["key", "value"]
    assert df.empty


def test_network_meta_columns_are_unchanged(tmp_path: Path) -> None:
    path = _record(_plain(), tmp_path)

    with open_record(path) as reader:
        df = reader.query(f'SELECT * FROM "{reader.network_meta}"')

    assert list(df.columns) == [
        "objective",
        "objective_constant",
        "solved",
        "multi_period",
        "period_count",
        "scenario_count",
    ]


def test_meta_is_cached_on_the_door(tmp_path: Path) -> None:
    path = _record(_plain(), tmp_path)
    with open_record(path) as reader:
        assert reader.meta is reader.meta


def test_missing_weighting_column_fails_at_the_door(tmp_path: Path) -> None:
    path = _record(_plain(), tmp_path)
    file = path / "attributes" / "snapshot_weighting_generators.parquet"
    scratch = file.with_suffix(".tmp")
    con = duckdb.connect()
    con.execute(
        f"COPY (SELECT * EXCLUDE (value) FROM read_parquet('{file}')) "
        f"TO '{scratch}' (FORMAT PARQUET)"
    )
    con.close()
    scratch.replace(file)

    with open_record(path) as reader, pytest.raises(CorruptRecordError):
        _ = reader.snapshot_weightings


def test_invalid_manifest_json_is_a_record_error(tmp_path: Path) -> None:
    path = _record(_plain(), tmp_path)
    (path / "manifest.json").write_text('{"meta": ')

    with pytest.raises(CorruptRecordError, match="manifest"):
        open_record(path)


def test_non_numeric_objective_is_a_record_error(tmp_path: Path) -> None:
    path = _record(_plain(), tmp_path)
    manifest = path / "manifest.json"
    doc = json.loads(manifest.read_text())
    doc["schema"]["meta"]["attributes"]["_objective"] = "not-a-number"
    manifest.write_text(json.dumps(doc))

    with (
        open_record(path) as reader,
        pytest.raises(CorruptRecordError, match="objective"),
    ):
        _ = reader.meta


def test_meta_of_a_solved_example(tmp_path: Path) -> None:
    n = solved(exportable(example_network("ac_dc_meshed")))
    path = _record(n, tmp_path)

    with open_record(path) as reader:
        meta = reader.meta

    assert meta.solved is True
    assert meta.objective == pytest.approx(n.objective)
    assert meta.objective_constant == pytest.approx(n.objective_constant)
    assert (meta.periods, meta.scenarios, meta.multi_period) == ((), (), False)


def test_meta_of_the_two_period_network(tmp_path: Path) -> None:
    n = two_period_network()
    n.investment_period_weightings["objective"] = [0.5, 0.25]
    n.investment_period_weightings["years"] = [10.0, 5.0]
    path = _record(n, tmp_path)

    with open_record(path) as reader:
        meta = reader.meta

    assert meta == RecordMeta(
        objective=None,
        objective_constant=None,
        periods=(
            PeriodWeighting(2020, 0.5, 10.0),
            PeriodWeighting(2030, 0.25, 5.0),
        ),
        scenarios=(),
        multi_period=True,
    )


def test_meta_of_the_stochastic_network(tmp_path: Path) -> None:
    n = exportable(example_network("stochastic_network"))
    path = _record(n, tmp_path)

    with open_record(path) as reader:
        meta = reader.meta

    assert meta.stochastic is True
    assert meta.multi_period is False
    assert [s.scenario for s in meta.scenarios] == ["high", "low", "med"]
    assert sum(s.weight for s in meta.scenarios) == pytest.approx(1.0)
