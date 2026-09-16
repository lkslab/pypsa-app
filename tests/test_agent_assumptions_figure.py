"""The techno-economic sign-off figure: the workflow's cost data drawn, not listed.

The pure parts (dataset lookup, CSV location, the cost preparation ported from
pypsa-eur, the figure) run against a small long-format costs fixture; the
service and route are covered in `test_agent_figures.py`.
"""

import json
import shutil
from pathlib import Path

import httpx
import pandas as pd
import pytest
import yaml

from pypsa_app.backend.services.agent import assumptions_figure as af
from pypsa_app.backend.services.agent.figure_spec import validate_figure

COSTS = Path(__file__).parent / "fixtures" / "costs"
COSTS_CFG = {
    "year": None,
    "fill_values": {
        "FOM": 0,
        "VOM": 0,
        "efficiency": 1,
        "fuel": 0,
        "investment": 0,
        "lifetime": 25,
        "CO2 intensity": 0,
        "discount rate": 0.07,
        "standing losses": 0,
    },
    "overwrites": {},
    "capital_cost": {},
    "marginal_cost": {},
}


def _workdir(tmp_path: Path, **config: object) -> Path:
    workdir = tmp_path / "checkout"
    (workdir / "config").mkdir(parents=True)
    (workdir / "data").mkdir()
    shutil.copy(COSTS / "versions.csv", workdir / "data" / "versions.csv")
    cfg = {
        "costs": COSTS_CFG,
        "data": {"costs": {"source": "archive", "version": "latest"}},
        "planning_horizons": [2030],
        **config,
    }
    (workdir / "config" / "config.default.yaml").write_text(yaml.safe_dump(cfg))
    return workdir


def _raw(year: int = 2030) -> pd.DataFrame:
    return pd.read_csv(COSTS / f"costs_{year}.csv")


# --- the dataset and the file ---------------------------------------------------


def test_dataset_entry_picks_the_latest_supported_row_of_the_source(
    tmp_path: Path,
) -> None:
    workdir = _workdir(tmp_path)
    cfg = yaml.safe_load((workdir / "config" / "config.default.yaml").read_text())

    entry = af.dataset_entry(workdir, cfg)

    assert entry == {
        "source": "archive",
        "version": "v0.15.0",
        "url": "https://costs.test/archive/v0.15.0",
    }


def test_dataset_entry_honours_an_explicit_version(tmp_path: Path) -> None:
    workdir = _workdir(tmp_path)
    cfg = {"data": {"costs": {"source": "archive", "version": "v0.14.0"}}}

    assert af.dataset_entry(workdir, cfg)["version"] == "v0.14.0"
    with pytest.raises(af.AssumptionsError, match=r"v0\.13\.0"):
        af.dataset_entry(
            workdir, {"data": {"costs": {"source": "archive", "version": "v0.13.0"}}}
        )


def test_dataset_entry_without_versions_csv_is_a_plain_refusal(tmp_path: Path) -> None:
    with pytest.raises(af.AssumptionsError, match=r"versions\.csv"):
        af.dataset_entry(tmp_path, {})


def test_cost_year_is_the_horizon_unless_costs_year_is_set() -> None:
    assert af.cost_year({"costs": {"year": None}}, 2040) == 2040
    assert af.cost_year({"costs": {"year": 2030}}, 2040) == 2030


def test_locate_reads_the_checkout_then_the_cache_then_fetches(tmp_path: Path) -> None:
    workdir = _workdir(tmp_path)
    cache = tmp_path / "cache"
    entry = {
        "source": "archive",
        "version": "v0.15.0",
        "url": "https://costs.test/archive/v0.15.0",
    }
    fetched: list[str] = []

    def fetch(url: str) -> bytes:
        fetched.append(url)
        return (COSTS / "costs_2030.csv").read_bytes()

    first = af.locate_costs_csv(workdir, cache, entry, 2030, fetch=fetch)
    second = af.locate_costs_csv(workdir, cache, entry, 2030, fetch=fetch)

    assert fetched == ["https://costs.test/archive/v0.15.0/costs_2030.csv"]
    assert first == second == cache / "costs" / "v0.15.0" / "costs_2030.csv"
    assert not list(cache.rglob("*.tmp"))

    retrieved = workdir / "data" / "costs" / "archive" / "v0.15.0" / "costs_2040.csv"
    retrieved.parent.mkdir(parents=True)
    shutil.copy(COSTS / "costs_2040.csv", retrieved)
    assert af.locate_costs_csv(workdir, cache, entry, 2040, fetch=fetch) == retrieved
    assert len(fetched) == 1


def test_a_failed_fetch_is_a_refusal_naming_the_version(tmp_path: Path) -> None:
    workdir = _workdir(tmp_path)
    entry = {"source": "archive", "version": "v0.15.0", "url": "https://costs.test/x"}

    def fetch(url: str) -> bytes:
        raise httpx.ConnectError("boom")

    with pytest.raises(af.AssumptionsError, match=r"v0\.15\.0"):
        af.locate_costs_csv(workdir, tmp_path / "cache", entry, 2030, fetch=fetch)
    assert not (tmp_path / "cache").exists()


# --- the preparation -------------------------------------------------------------


def test_prepare_annuitises_investment_like_pypsa_eur() -> None:
    table = af.prepare_costs_table(_raw(), COSTS_CFG)

    rate, lifetime, fom, investment = 0.07, 30.0, 1.2167, 1383.3059e3
    annuity = rate / (1 - 1 / (1 + rate) ** lifetime)
    assert table.loc["onwind", "investment"] == pytest.approx(investment)
    assert table.loc["onwind", "capital_cost"] == pytest.approx(
        (annuity + fom / 100) * investment
    )
    # Fill values land where the CSV is silent: onwind has no fuel or efficiency.
    assert table.loc["onwind", "efficiency"] == 1
    assert table.loc["onwind", "marginal_cost"] == pytest.approx(1.8033)


def test_prepare_takes_gas_fuel_into_the_turbines_and_solar_from_utility() -> None:
    table = af.prepare_costs_table(_raw(), COSTS_CFG)

    assert table.loc["CCGT", "fuel"] == pytest.approx(28.4158)
    assert table.loc["CCGT", "marginal_cost"] == pytest.approx(5.6104 + 28.4158 / 0.58)
    assert (
        table.loc["solar", "capital_cost"] == table.loc["solar-utility", "capital_cost"]
    )
    assert table.loc["battery storage", "investment_unit"] == "EUR/kWh"
    assert table.loc["onwind", "source"] == "DEA technology catalogue"


def test_prepare_applies_config_overwrites_before_and_after_the_annuity() -> None:
    cfg = {
        **COSTS_CFG,
        "overwrites": {"investment": {"onwind": 1000e3}, "lifetime": {"onwind": 20}},
        "capital_cost": {"CCGT": 12345.0},
    }

    table = af.prepare_costs_table(_raw(), cfg)

    rate = 0.07
    annuity = rate / (1 - 1 / (1 + rate) ** 20)
    assert table.loc["onwind", "capital_cost"] == pytest.approx(
        (annuity + 0.012167) * 1000e3
    )
    assert table.loc["CCGT", "capital_cost"] == 12345.0


def test_default_technologies_follow_the_electricity_config_through_the_map() -> None:
    cfg = {
        "electricity": {
            "renewable_carriers": ["solar", "onwind", "offwind-ac", "offwind-dc"],
            "conventional_carriers": ["nuclear", "CCGT"],
            "extendable_carriers": {"StorageUnit": ["battery"], "Store": ["H2"]},
        }
    }

    techs = af.default_technologies(cfg)

    assert techs == [
        "solar",
        "onwind",
        "offwind",
        "nuclear",
        "CCGT",
        "battery inverter",
        "battery storage",
        "electrolysis",
        "fuel cell",
        "hydrogen storage underground",
    ]


# --- the figure ------------------------------------------------------------------


def test_build_figure_validates_with_one_series_per_horizon_and_panel() -> None:
    tables = {
        2030: af.prepare_costs_table(_raw(2030), COSTS_CFG),
        2040: af.prepare_costs_table(_raw(2040), COSTS_CFG),
    }

    figure = af.build_assumptions_figure(tables, ["onwind", "CCGT", "battery storage"])

    spec = validate_figure(json.dumps(figure).encode(), max_bytes=1 << 20)
    assert spec.height >= 240
    # Five panels the data provides (investment per kW and per kWh, efficiency,
    # lifetime, fuel), one bar series per horizon on each.
    assert [(t["text"], t["subtext"]) for t in figure["option"]["title"]] == [
        ("Investment", "EUR/kW"),
        ("Storage", "EUR/kWh"),
        ("Efficiency", "per unit"),
        ("Lifetime", "years"),
        ("Fuel cost", "EUR/MWh th"),
    ]
    assert len(figure["option"]["series"]) == 5 * 2
    assert set(figure["datasets"]) == {"h2030", "h2040"}
    columns = figure["datasets"]["h2040"]["columns"]
    rows = {
        r[0]: dict(zip(columns, r, strict=True))
        for r in figure["datasets"]["h2040"]["rows"]
    }
    assert rows["onwind"]["capex_eur_per_kw"] == pytest.approx(1200.0)
    assert rows["onwind"]["capex_eur_per_kwh"] is None  # not a store
    assert rows["battery storage"]["capex_eur_per_kwh"] == pytest.approx(120.0)
    assert rows["battery storage"]["capex_eur_per_kw"] is None
    assert rows["CCGT"]["fuel_eur_per_mwh_th"] == pytest.approx(28.4158)
    # onwind has no efficiency or fuel row: fill values draw no bar.
    assert rows["onwind"]["efficiency"] is None
    assert rows["onwind"]["fuel_eur_per_mwh_th"] is None
    assert figure["option"]["legend"]["data"] == ["2030", "2040"]


def test_build_figure_drops_panels_the_data_does_not_provide() -> None:
    tables = {2030: af.prepare_costs_table(_raw(2030), COSTS_CFG)}

    figure = af.build_assumptions_figure(tables, ["onwind", "solar"])

    assert [t["text"] for t in figure["option"]["title"]] == ["Investment", "Lifetime"]
    assert len(figure["option"]["series"]) == 2


def test_technology_numbers_are_json_friendly() -> None:
    table = af.prepare_costs_table(_raw(), COSTS_CFG)

    numbers = af.technology_numbers(table, "battery storage")

    assert numbers["capex_eur_per_kw"] == pytest.approx(189.861)
    assert numbers["fuel_eur_per_mwh_th"] == 0
    assert json.dumps(numbers)
