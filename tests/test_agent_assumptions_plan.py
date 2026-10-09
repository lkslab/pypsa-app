"""The assumptions plan: the default from config and specs, a posted plan
validated against the cost data, and the template's inputs from a plan."""

from pathlib import Path

import pandas as pd
import pytest

from pypsa_app.backend.schemas.agent import (
    AgentAssumptionsGroup,
    AgentAssumptionsPlan,
)
from pypsa_app.backend.services.agent import assumptions_plan as ap
from pypsa_app.backend.services.agent.assumptions_figure import prepare_costs_table

COSTS = Path(__file__).parent / "fixtures" / "costs"
COSTS_CFG = {
    "fill_values": {
        "FOM": 0,
        "VOM": 0,
        "efficiency": 1,
        "fuel": 0,
        "investment": 0,
        "lifetime": 25,
        "discount rate": 0.07,
    }
}
CFG = {
    "electricity": {
        "renewable_carriers": ["onwind", "solar"],
        "conventional_carriers": ["CCGT"],
        "extendable_carriers": {"StorageUnit": ["battery"]},
    }
}


@pytest.fixture(scope="module")
def tables() -> dict[int, pd.DataFrame]:
    raw = pd.read_csv(COSTS / "costs_2030.csv")
    return {2030: prepare_costs_table(raw, COSTS_CFG)}


def test_default_plan_is_the_electricity_config_in_one_power_block(tables) -> None:
    plan = ap.default_plan(CFG, tables)

    assert plan.technologies == [
        "onwind",
        "solar",
        "CCGT",
        "battery inverter",
        "battery storage",
    ]
    assert [(g.label, g.technologies) for g in plan.groups] == [
        ("Power", plan.technologies)
    ]
    assert plan.efficiency_kinds == {}
    assert plan.side_products == {}


def test_default_plan_extends_by_settled_sector_and_groups_by_the_table(
    tables,
) -> None:
    plan = ap.default_plan(CFG, tables, sectors=["heating"])

    # Only the heating rows the fixture holds are added, in a Heat block.
    assert plan.technologies[-1] == "central air-sourced heat pump"
    assert [g.label for g in plan.groups] == ["Power", "Heat"]
    assert plan.efficiency_kinds == {"central air-sourced heat pump": "cop"}


def test_default_plan_for_all_sectors_adds_every_row_the_data_holds(tables) -> None:
    plan = ap.default_plan(CFG, tables, sectors="all")

    assert "central air-sourced heat pump" in plan.technologies
    # biomass-to-methanol is on by default and named in the biomass rows, its
    # power and heat outputs read as side products
    assert "biomass-to-methanol" in plan.technologies
    assert plan.side_products["biomass-to-methanol"] == ["electricity", "heat"]
    # a row no sector names stays out
    assert "solar-utility" not in plan.technologies


def test_explicit_plan_groups_what_it_is_given_and_adds_nothing(tables) -> None:
    plan = ap.explicit_plan(
        ["biomass-to-methanol", "onwind", "onwind", "central air-sourced heat pump"],
        tables,
    )

    assert plan.technologies == [
        "biomass-to-methanol",
        "onwind",
        "central air-sourced heat pump",
    ]
    assert [g.label for g in plan.groups] == ["Fuels", "Power", "Heat"]
    # Side products come from the raw `efficiency-<product>` rows.
    assert plan.side_products == {"biomass-to-methanol": ["electricity", "heat"]}


def test_catalogue_rows_say_what_the_data_provides(tables) -> None:
    rows = {r["id"]: r for r in ap.catalogue_rows(tables)}

    assert rows["onwind"]["provides"] == ["investment", "lifetime", "FOM", "VOM"]
    assert rows["onwind"]["investment_unit"] == "EUR/kW"
    assert rows["onwind"]["source"] == "DEA technology catalogue"
    assert rows["gas"]["provides"] == ["fuel"]
    assert rows["biomass-to-methanol"]["side_products"] == ["electricity", "heat"]
    assert rows["CCGT"]["side_products"] == []


def test_validate_plan_drops_unknowns_and_repartitions_the_groups(tables) -> None:
    default = ap.default_plan(CFG, tables)
    posted = AgentAssumptionsPlan(
        technologies=["onwind", "warp drive", "CCGT", "gas", "solar"],
        groups=[
            AgentAssumptionsGroup(label="Wind", technologies=["onwind", "warp drive"]),
            AgentAssumptionsGroup(label="Gas", technologies=["CCGT", "nuclear"]),
        ],
        efficiency_kinds={"CCGT": "efficiency", "warp drive": "cop"},
        side_products={"CCGT": ["heat"], "warp drive": ["electricity"]},
        plain_summary="wind against gas",
    )

    plan, notes = ap.validate_plan(posted, tables, default)

    assert plan.technologies == ["onwind", "CCGT", "gas", "solar"]
    assert [(g.label, g.technologies) for g in plan.groups] == [
        ("Wind", ["onwind"]),
        ("Gas", ["CCGT"]),
        ("Other", ["gas", "solar"]),
    ]
    assert plan.efficiency_kinds == {"CCGT": "efficiency"}
    assert plan.side_products == {}
    assert plan.plain_summary == "wind against gas"
    assert notes == [
        "Dropped technologies the cost data lacks: warp drive",
        "Dropped side products the data lacks for CCGT: heat",
    ]


def test_validate_plan_caps_the_list_and_falls_back_when_nothing_is_known(
    tables,
) -> None:
    default = ap.default_plan(CFG, tables)
    raw = pd.DataFrame(
        [
            {"technology": f"tech {i}", "parameter": "investment", "value": 1.0 + i}
            for i in range(ap.MAX_PLAN_TECHNOLOGIES + 2)
        ]
    ).assign(unit="EUR/kW", source="x")
    wide = {2030: prepare_costs_table(raw, COSTS_CFG)}
    many = AgentAssumptionsPlan(technologies=ap.known_rows(wide))

    plan, notes = ap.validate_plan(many, wide, default)

    assert len(plan.technologies) == ap.MAX_PLAN_TECHNOLOGIES
    assert any("Kept the first" in n for n in notes)

    plan, notes = ap.validate_plan(
        AgentAssumptionsPlan(technologies=["nothing"]), tables, default
    )

    assert plan == default
    assert notes[-1].endswith("drew the default")


def test_template_args_map_groups_to_sectors_and_kinds_to_efficiencies(
    tables,
) -> None:
    plan = ap.explicit_plan(
        ["onwind", "central air-sourced heat pump", "biomass-to-methanol"], tables
    )

    techs, sectors, efficiencies = ap.template_args(plan, tables)

    assert techs == ["onwind", "central air-sourced heat pump", "biomass-to-methanol"]
    assert sectors == {
        "onwind": "Power",
        "central air-sourced heat pump": "Heat",
        "biomass-to-methanol": "Fuels",
    }
    cop = efficiencies["central air-sourced heat pump"]
    assert (cop.value, cop.kind, cop.side_products) == (3.2, "cop", {})
    methanol = efficiencies["biomass-to-methanol"]
    assert methanol.kind == "efficiency"
    assert methanol.value == 0.61
    assert methanol.side_products == {"electricity": 0.02, "heat": 0.22}
    assert "onwind" not in efficiencies
