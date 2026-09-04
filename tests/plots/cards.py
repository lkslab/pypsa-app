"""The CardCase table test_cards.py renders against.

One case per (card, mode) combination the ported card supports. `suffix`
names the pin file under tests/fixtures/plots/expected/<card><suffix>.json
and disambiguates modes of the same card (plain vs +ref).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class CardCase:
    """One card render the QA harness exercises.

    mode selects the CLI shape test_cards.py builds:
      single        --network/--source, --reference none
      ref           --network/--source, --reference the same network
                    (self-reference: a zero-delta exercise of the
                    reference path with no second solved network needed)
      multi         --networks/--sources (comparative cards)
      compare_runs  --network/--source plus --network-b/--source-b
    """

    card: str
    suffix: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    mode: Literal["single", "ref", "multi", "compare_runs"] = "single"


CARDS: list[CardCase] = [
    CardCase(card="capacity_mix", suffix="", mode="single"),
    CardCase(card="capacity_mix", suffix="+ref", mode="ref"),
    CardCase(card="assumptions", suffix="", mode="single"),
    CardCase(card="demand_validation", suffix="", mode="single"),
    # the QA fixture spans one week, not a year (168 unscaled snapshot
    # weights): its ~0.06 TWh/a total falls below the card's real-world
    # default min_twh=0.5, so a plain render draws zero bars. Lower the
    # threshold so this case actually exercises the bar chart.
    CardCase(
        card="demand_breakdown", suffix="", params={"min_twh": 0.01}, mode="single"
    ),
    CardCase(card="network_map", suffix="", mode="single"),
    CardCase(
        card="network_map", suffix="+fleet", params={"layer": "fleet"}, mode="single"
    ),
    CardCase(
        card="network_map", suffix="+grid", params={"layer": "grid"}, mode="single"
    ),
    # optimised defaults to True (the plain case above already covers it);
    # this case exercises the brownfield (as-built p_nom) branch instead
    CardCase(
        card="network_map",
        suffix="+brownfield",
        params={"optimised": False},
        mode="single",
    ),
    CardCase(card="dispatch", suffix="", mode="single"),
    CardCase(card="dispatch", suffix="+ref", mode="ref"),
    CardCase(card="dispatch_weeks", suffix="", mode="single"),
    CardCase(card="dispatch_weeks", suffix="+ref", mode="ref"),
    # the fixture's one week of hourly load draws energy_balance's supply/
    # withdrawal in the ~0.001-0.06 TWh/a range: the real-world default
    # min_twh=0.05 leaves only "Electricity" (withdrawal) above threshold, a
    # near-empty bar chart. Lower it so the plain render is non-degenerate.
    CardCase(
        card="energy_balance", suffix="", params={"min_twh": 0.001}, mode="single"
    ),
    CardCase(
        card="energy_balance",
        suffix="+ref",
        params={"min_twh": 0.001},
        mode="ref",
    ),
    CardCase(card="marginal_prices", suffix="", mode="single"),
    CardCase(card="marginal_prices", suffix="+ref", mode="ref"),
    CardCase(card="price_duration", suffix="", mode="single"),
    CardCase(card="price_duration", suffix="+ref", mode="ref"),
    CardCase(card="price_heatmap", suffix="", mode="single"),
    CardCase(card="price_heatmap", suffix="+ref", mode="ref"),
    CardCase(card="merit_order", suffix="", mode="single"),
    CardCase(card="merit_order", suffix="+ref", mode="ref"),
    CardCase(
        card="merit_order",
        suffix="+subset",
        params={"nodes": "GB0 0,GB0 1"},
        mode="single",
    ),
    CardCase(card="system_cost", suffix="", mode="single"),
    CardCase(card="system_cost", suffix="+ref", mode="ref"),
    # the fixture's binding CO2 constraint keeps both carriers under the
    # real-world default min_mt=0.01 (CCGT 0.006, OCGT 0.001 Mt/a over one
    # week): a plain render would draw zero bars. Lower it so it isn't empty.
    CardCase(card="emissions", suffix="", params={"min_mt": 0.0005}, mode="single"),
    CardCase(
        card="emissions", suffix="+ref", params={"min_mt": 0.0005}, mode="ref"
    ),
    CardCase(card="energy_flows", suffix="", mode="single"),
    # the fixture carries only AC/DC transmission -- no H2/gas/co2 pipeline
    # links -- so flow_map's non-elec carriers hit its own "wrong ask" error
    # path (see test_flow_map_h2_without_pipelines_errors) rather than a
    # renderable case; only the default elec carrier is QA'd here.
    CardCase(card="flow_map", suffix="", mode="single"),
    CardCase(
        card="region_map",
        suffix="+price",
        params={"quantity": "price"},
        mode="single",
    ),
    CardCase(
        card="region_map",
        suffix="+demand",
        params={"quantity": "demand"},
        mode="single",
    ),
    CardCase(card="compare_runs", suffix="", mode="compare_runs"),
    CardCase(
        card="pathway_expansion",
        suffix="",
        params={"horizons": [2030, 2050]},
        mode="multi",
    ),
    CardCase(card="compare_capacity_mix", suffix="", mode="multi"),
    # same fixture-scale degeneracy as demand_breakdown's min_twh override
    CardCase(
        card="compare_demand_breakdown",
        suffix="",
        params={"min_twh": 0.01},
        mode="multi",
    ),
    # same fixture-scale degeneracy as energy_balance's min_twh override
    CardCase(
        card="compare_energy_balance",
        suffix="",
        params={"min_twh": 0.001},
        mode="multi",
    ),
    CardCase(card="compare_system_cost", suffix="", mode="multi"),
    # same fixture-scale degeneracy as emissions' min_mt override
    CardCase(
        card="compare_emissions", suffix="", params={"min_mt": 0.0005}, mode="multi"
    ),
    CardCase(card="compare_scenarios", suffix="", mode="multi"),
]
