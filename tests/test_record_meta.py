"""The weighting, period, scenario and meta views and the typed accessor.

Each test writes a network to a record the way the app does and reads the new
facts back through `record_sql` / `record_meta`.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import duckdb
import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.workdir.record import write_network_record
from recordstats.errors import CorruptRecordError
from recordstats.record import open_record
from recordstats.views import (
    PeriodWeighting,
    RecordMeta,
    ScenarioWeight,
    record_meta,
    record_sql,
)
from tests.helpers.networks import example_network

if TYPE_CHECKING:
    from pathlib import Path


def _record(n: pypsa.Network, tmp_path: Path) -> Path:
    dest = tmp_path / "rec"
    write_network_record(n, dest)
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
    n = _plain(pd.MultiIndex.from_product([[2020, 2030], [0, 1]]))
    n.investment_periods = [2020, 2030]
    n.generators.loc["g", ["build_year", "lifetime"]] = [2020, 20]
    return n


def test_snapshot_weightings_per_column_and_exact(tmp_path: Path) -> None:
    n = _plain()
    n.snapshot_weightings["objective"] = [1.0, 2.0, 3.0]
    n.snapshot_weightings["generators"] = [4.0, 5.0, 6.0]
    n.snapshot_weightings["stores"] = [0.5, 0.25, 0.125]
    path = _record(n, tmp_path)

    with record_sql(path) as sql:
        sql.materialize_views()
        df = sql.query(f'SELECT * FROM "{sql.snapshot_weightings}" ORDER BY snapshot')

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

    meta = record_meta(path)
    with record_sql(path) as sql:
        sql.materialize_views()
        periods = sql.query(f'SELECT * FROM "{sql.period_weightings}" ORDER BY period')
        snaps = sql.query(
            f'SELECT period, snapshot FROM "{sql.snapshot_weightings}" '
            "ORDER BY period, snapshot"
        )
        row = sql.query(f'SELECT * FROM "{sql.network_meta}"').iloc[0]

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
    n = example_network("stochastic_network")
    path = _record(n, tmp_path)

    meta = record_meta(path)
    with record_sql(path) as sql:
        sql.materialize_views()
        df = sql.query(f'SELECT * FROM "{sql.scenario_weightings}" ORDER BY scenario')
        row = sql.query(f'SELECT * FROM "{sql.network_meta}"').iloc[0]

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

    meta = record_meta(path)
    with record_sql(path) as sql:
        row = sql.query(f'SELECT * FROM "{sql.network_meta}"').iloc[0]

    assert meta.solved is True
    assert (meta.objective, meta.objective_constant) == (12.5, 3.0)
    assert bool(row["solved"]) is True
    assert row["objective"] == 12.5
    assert row["objective_constant"] == 3.0


def test_unsolved_network_is_null(tmp_path: Path) -> None:
    path = _record(_plain(), tmp_path)

    meta = record_meta(path)
    with record_sql(path) as sql:
        row = sql.query(f'SELECT * FROM "{sql.network_meta}"').iloc[0]

    assert meta.solved is False
    assert meta.objective is None
    assert meta.objective_constant is None
    assert bool(row["solved"]) is False
    assert pd.isna(row["objective"])
    assert pd.isna(row["objective_constant"])


def test_single_period_deterministic_has_empty_axes(tmp_path: Path) -> None:
    path = _record(_plain(), tmp_path)

    meta = record_meta(path)
    with record_sql(path) as sql:
        sql.materialize_views()
        periods = sql.query(f'SELECT * FROM "{sql.period_weightings}"')
        scenarios = sql.query(f'SELECT * FROM "{sql.scenario_weightings}"')
        row = sql.query(f'SELECT * FROM "{sql.network_meta}"').iloc[0]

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

    with record_sql(path) as sql:
        views = sql.materialize_views()
        rows = sql.query(
            f'SELECT key, value FROM "{sql.network_metadata}" ORDER BY key'
        )
        nested = sql.query(
            "SELECT CAST(json_extract(value, '$.clustering.n_clusters') AS INTEGER) "
            f"AS n FROM \"{sql.network_metadata}\" WHERE key = 'run'"
        )

    assert "network_metadata" in views
    assert rows["key"].tolist() == ["countries", "run", "scalar"]
    assert [json.loads(v) for v in rows["value"]] == [
        ["DE", "FR"],
        {"clustering": {"n_clusters": 37}},
        1.5,
    ]
    assert nested["n"].tolist() == [37]


def test_empty_meta_yields_the_view_with_zero_rows(tmp_path: Path) -> None:
    path = _record(_plain(), tmp_path)

    with record_sql(path) as sql:
        df = sql.query(f'SELECT * FROM "{sql.network_metadata}"')

    assert list(df.columns) == ["key", "value"]
    assert df.empty


def test_network_meta_columns_are_unchanged(tmp_path: Path) -> None:
    path = _record(_plain(), tmp_path)

    with record_sql(path) as sql:
        df = sql.query(f'SELECT * FROM "{sql.network_meta}"')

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
    with record_sql(path) as sql:
        assert sql.meta is sql.meta


def test_missing_weighting_column_fails_at_the_door(tmp_path: Path) -> None:
    path = _record(_plain(), tmp_path)
    file = path / "dims" / "timestep.parquet"
    scratch = file.with_suffix(".tmp")
    con = duckdb.connect()
    con.execute(
        f"COPY (SELECT * EXCLUDE (generators) FROM read_parquet('{file}')) "
        f"TO '{scratch}' (FORMAT PARQUET)"
    )
    con.close()
    scratch.replace(file)

    with record_sql(path) as sql, pytest.raises(CorruptRecordError):
        _ = sql.snapshot_weightings


def test_invalid_manifest_json_is_a_record_error(tmp_path: Path) -> None:
    path = _record(_plain(), tmp_path)
    (path / "manifest.json").write_text('{"meta": ')

    with pytest.raises(CorruptRecordError, match="manifest"):
        open_record(path)
    with pytest.raises(CorruptRecordError):
        record_meta(path)


def test_non_numeric_objective_is_a_record_error(tmp_path: Path) -> None:
    path = _record(_plain(), tmp_path)
    manifest = path / "manifest.json"
    doc = json.loads(manifest.read_text())
    doc["meta"]["pypsa"]["attributes"]["_objective"] = "not-a-number"
    manifest.write_text(json.dumps(doc))

    with pytest.raises(CorruptRecordError, match="objective"):
        record_meta(path)
