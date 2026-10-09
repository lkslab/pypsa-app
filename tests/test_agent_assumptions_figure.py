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
from pypsa_app.backend.services.agent.figure_templates import CapacityFactor
from pypsa_app.backend.services.figures.spec import validate_figure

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
    # Four panels the data provides (investment per kW and per kWh, efficiency,
    # fuel), each over the technologies that have the quantity, one series
    # per horizon: bars on the cost panels, points on the efficiency one.
    # Each panel is titled, its unit is its value axis' name (the hover's
    # unit), and grid and title carry the `panel` id the client keeps.
    option = figure["option"]
    assert [(t["text"], t["subtext"]) for t in option["title"]] == [
        ("Investment", ""),
        ("Storage energy", ""),
        ("Efficiency", ""),
        ("Fuel cost", ""),
    ]
    assert [y["name"] for y in option["yAxis"]] == [
        "EUR/kW",
        "EUR/kWh",
        "per unit",
        "EUR/MWh th",
    ]
    ids = [f"panel-{i}" for i in range(4)]
    assert [t["id"] for t in option["title"]] == [g["id"] for g in option["grid"]]
    assert [t["id"] for t in option["title"]] == ids
    # The battery's power capacity (its inverter) joins the per-kW panel and
    # its round trip the efficiency one, each tick saying what it reads in.
    assert [x["data"] for x in option["xAxis"]] == [
        ["onwind", "CCGT", {"value": "battery storage", "unit": "EUR/kW power"}],
        ["battery storage"],
        ["CCGT", {"value": "battery storage", "unit": "round trip"}],
        # The fuel panel is keyed by the fuel, naming what burns it.
        [{"value": "gas", "note": ["CCGT"]}],
    ]
    kinds = [(s["type"], s["name"]) for s in figure["option"]["series"]]
    assert kinds == [
        ("bar", "2030"),
        ("bar", "2040"),
        ("bar", "2030"),
        ("bar", "2040"),
        ("scatter", "battery storage"),
        ("scatter", "2030"),
        ("scatter", "2040"),
        ("bar", "2030"),
        ("bar", "2040"),
    ]
    # Across horizons every series keeps the carrier colours and the later
    # horizon is toned down; bar labels stay off.
    first, second = figure["option"]["series"][:2]
    assert first["colorBy"] == second["colorBy"] == "data"
    assert first["itemStyle"]["opacity"] == 1.0
    assert second["itemStyle"]["opacity"] == pytest.approx(0.35)
    assert first["label"]["show"] is False
    assert set(figure["datasets"]) == {"h2030", "h2040", "efficiencies", "fuels"}
    columns = figure["datasets"]["h2040"]["columns"]
    rows = {
        r[0]: dict(zip(columns, r, strict=True))
        for r in figure["datasets"]["h2040"]["rows"]
    }
    assert rows["onwind"]["capex_eur_per_kw"] == 1200
    assert rows["onwind"]["capex_eur_per_kwh"] is None  # not a store
    assert rows["battery storage"]["capex_eur_per_kwh"] == pytest.approx(120.0)
    assert rows["battery storage"]["capex_eur_per_kw"] == 214  # the inverter
    round_trip = next(
        s for s in figure["option"]["series"] if s["name"] == "battery storage"
    )
    assert round_trip["data"][0]["value"] == ["battery storage", 0.92]
    assert round_trip["label"]["formatter"] == "{@[1]}"
    assert rows["CCGT"]["fuel_eur_per_mwh_th"] == pytest.approx(28.4)
    # onwind has no efficiency or fuel row: fill values draw nothing.
    assert rows["onwind"]["efficiency"] is None
    assert rows["onwind"]["fuel_eur_per_mwh_th"] is None
    legend = figure["option"]["legend"]["data"]
    assert [(e["name"], e["itemStyle"]["opacity"]) for e in legend] == [
        ("2030", 1.0),
        ("2040", pytest.approx(0.35)),
    ]


def test_build_figure_drops_panels_the_data_does_not_provide() -> None:
    tables = {2030: af.prepare_costs_table(_raw(2030), COSTS_CFG)}

    figure = af.build_assumptions_figure(tables, ["onwind", "solar"])

    # Renewables carry no efficiency, fuel or per-kWh investment; lifetime is
    # not charted at all.
    assert [t["text"] for t in figure["option"]["title"]] == ["Investment"]
    (bars,) = figure["option"]["series"]
    # One horizon: bars coloured by carrier, values labelled, corners rounded.
    assert bars["colorBy"] == "data"
    # Each bar carries its row's source for the hover.
    assert bars["data"] == [
        {"name": "onwind", "value": 1383, "detail": "DEA technology catalogue"},
        {"name": "solar", "value": 683, "detail": "DEA technology catalogue"},
    ]
    assert bars["label"]["show"] is True
    assert bars["itemStyle"]["borderRadius"] == [5, 5, 0, 0]
    assert "legend" not in figure["option"]


def test_capacity_factors_draw_a_range_with_the_mean_beside_efficiencies() -> None:
    tables = {2030: af.prepare_costs_table(_raw(2030), COSTS_CFG)}
    cfs = {
        "onwind": CapacityFactor(
            low_region="IT", low=0.17, high_region="IE", high=0.39, mean=0.27
        )
    }

    figure = af.build_assumptions_figure(tables, ["onwind", "CCGT"], cfs)

    validate_figure(json.dumps(figure).encode(), max_bytes=1 << 20)
    titles = {t["text"]: t["subtext"] for t in figure["option"]["title"]}
    assert titles["Efficiency"] == "range: lowest to highest region, dash at the mean"
    efficiency = figure["option"]["xAxis"][
        [t["text"] for t in figure["option"]["title"]].index("Efficiency")
    ]
    assert efficiency["data"] == [
        {"value": "onwind", "unit": "capacity factor"},
        "CCGT",
    ]
    by_kind = {(s["type"], s["name"]): s for s in figure["option"]["series"]}
    span = by_kind[("line", "onwind")]
    assert [(d["name"], d["value"]) for d in span["data"]] == [
        ("IT", ["onwind", 0.17]),
        ("IE", ["onwind", 0.39]),
    ]
    mean = by_kind[("scatter", "onwind")]
    assert mean["data"][0]["value"] == ["onwind", 0.27]
    assert "label" not in mean["data"][0]
    points = by_kind[("scatter", "2030")]
    assert points["data"] == [{"name": "CCGT", "value": ["CCGT", 0.58]}]
    assert figure["datasets"]["capacity_factors"]["rows"] == [
        ["onwind", "IT", 0.17, "IE", 0.39, 0.27]
    ]


def test_technology_numbers_are_json_friendly() -> None:
    table = af.prepare_costs_table(_raw(), COSTS_CFG)

    numbers = af.technology_numbers(table, "battery storage")

    assert numbers["capex_eur_per_kw"] == pytest.approx(189.861)
    assert numbers["fuel_eur_per_mwh_th"] == 0
    assert json.dumps(numbers)


# --- the user's changes -----------------------------------------------------------


def test_parse_overrides_reads_the_specs_entry_form() -> None:
    parsed, ignored = af.parse_overrides(
        [
            "onwind investment 1200 EUR/kW (2030)",
            "CCGT efficiency 0,6 per unit",
            "battery storage lifetime 30 years (2040)",
            "onwind cheaper please",
            42,
        ]
    )

    assert [
        (o.technology, o.attribute, o.value, o.unit, o.horizon) for o in parsed
    ] == [
        ("onwind", "investment", 1200.0, "EUR/kW", 2030),
        ("CCGT", "efficiency", 0.6, "per unit", None),
        ("battery storage", "lifetime", 30.0, "years", 2040),
    ]
    assert len(ignored) == 2
    assert ignored[0].startswith("Ignored assumption 'onwind cheaper please'")
    assert af.parse_overrides(None) == ([], [])


def test_apply_overrides_changes_the_cell_recomputes_costs_and_marks_the_bar() -> None:
    tables = {
        2030: af.prepare_costs_table(_raw(2030), COSTS_CFG),
        2040: af.prepare_costs_table(_raw(2040), COSTS_CFG),
    }
    before = float(tables[2030].loc["onwind", "capital_cost"])
    parsed, _ = af.parse_overrides(
        [
            "onwind investment 1200 EUR/kW (2030)",
            "CCGT efficiency 0.6 per unit",
            "warp drive investment 1 EUR/kW (2030)",
            "onwind investment 1 EUR/kW (2050)",
        ]
    )

    details, ignored = af.apply_overrides(tables, parsed)

    dea = "(DEA technology catalogue)"
    assert tables[2030].loc["onwind", "investment"] == 1200e3
    assert tables[2030].loc["onwind", "capital_cost"] < before
    # No horizon: every table.
    assert tables[2030].loc["CCGT", "efficiency"] == 0.6
    assert tables[2040].loc["CCGT", "efficiency"] == 0.6
    assert details == {
        "2030": {
            "onwind": f"investment changed by you from 1383.31 {dea}",
            "CCGT": f"efficiency changed by you from 0.58 {dea}",
        },
        "2040": {"CCGT": f"efficiency changed by you from 0.58 {dea}"},
    }
    assert [i.split(":")[0] for i in ignored] == [
        "Ignored assumption 'warp drive investment 1 EUR/kW (2030)'",
        "Ignored assumption 'onwind investment 1 EUR/kW (2050)'",
    ]

    figure = af.build_assumptions_figure(tables, ["onwind", "solar"], details=details)

    investment = next(s for s in figure["option"]["series"] if s["name"] == "2030")
    assert investment["data"][0] == {
        "name": "onwind",
        "value": 1200,
        "detail": f"investment changed by you from 1383.31 {dea}",
    }
    assert investment["data"][1]["detail"] == "DEA technology catalogue"
