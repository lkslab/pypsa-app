---
id: food-beverages-demand
title: Food, beverages & tobacco demand
summary: 'Industrial energy demand of the food, beverages and tobacco sector — process
  heat (ovens, drying, steam), refrigeration and machinery electricity — and how it
  is quantified, located, projected and served in the model.

  '
when_to_use:
- add or change food industry demand
- food and beverage processing energy
- dairy / brewery / bakery energy demand
- electrify food-industry heat
- food industry steam and boilers
- refrigeration and cooling load of food processing
- tobacco industry energy
- decarbonise food manufacturing
- grow the food sector in a scenario
- food industry heat pumps
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - Process-level products (dairy, brewing, baking, sugar) rather than one FBT aggregate
  - Temperature-banded process heat and process cooling demand per process
  - Cross-cutting technologies (steam systems, refrigeration, motors) shared across
    subsectors
  - Efficiency-measure diffusion over time instead of a single best-in-class blend
    factor
  sources:
  - https://www.forecast-model.eu/
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_industrial_energy_demand_per_country_today.py:FC_IND_FBT_E;
      scripts/build_industry_sector_ratios.py:food_beverages_tobacco; scripts/build_industrial_production_per_node.py:sector_mapping;
      scripts/prepare_sector_network.py:add_industry
  levers:
  - key: sector.industry
    effect: Master switch for industrial demand incl. food, beverages & tobacco.
    default: 'true'
    provenance: config/config.default.yaml:industry; scripts/prepare_sector_network.py:options["industry"]
  - key: industry.sector_ratios_fraction_future
    effect: Per-year blend between today's country energy intensities and the electrified/biomass
      best-in-class ratios.
    default: '{2020: 0.0, 2025: 0.05, 2030: 0.2, 2035: 0.45, 2040: 0.7, 2045: 0.85,
      2050: 1.0}'
    provenance: config/config.default.yaml:sector_ratios_fraction_future; scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future
  - key: industry.reference_year
    effect: JRC-IDEES year for today's energy demand and production index.
    default: '2023'
    provenance: config/config.default.yaml:reference_year; scripts/build_industrial_production_per_country.py:reference_year
  boundary:
  - variant: Let the model choose how food process heat is supplied (heat pumps, e-boilers,
      biomass, gas, H2)
    rung: L0
    note: 'sector.industry_heat.enable: true (method industry-heat-endogenous): food,
      beverages and tobacco heat split by the Fleiter et al. 2025 row of data/industry_heat_temperature_shares.csv
      (largely below 200 °C) into bands with heat pumps, electric boilers, biomass
      and gas competing — industry-process-heat-endogenous.'
  - variant: Faster/slower efficiency transformation of the sector
    rung: L1
    note: industry.sector_ratios_fraction_future per-year values.
  - variant: Change food-sector production trajectory
    rung: L2
    note: No config key — build_industrial_production_per_country_tomorrow leaves
      this sector untouched; add a scaling for its column there (small localised edit).
  - variant: Change the exogenous future carrier assumption (e.g. steam to hydrogen
      instead of biomass)
    rung: L2
    note: Edit food_beverages_tobacco() in build_industry_sector_ratios.py.
  - variant: Site-based spatial allocation (food factories instead of population)
    rung: L3
    note: Needs a facility dataset plus a sector_mapping entry in build_industrial_production_per_node.py
      / build_industrial_energy_demand_per_node_today.py and a matching key column
      in build_industrial_distribution_key.py.
  - variant: Disaggregate into sub-branches (dairy, brewing, ...) with own processes
    rung: L5
    note: Bespoke; JRC-IDEES aggregate is the finest resolution wired in.
  where:
  - change: Production trajectory
    anchor: rule build_industrial_production_per_country_tomorrow / its script
    provenance: scripts/build_industrial_production_per_country_tomorrow.py:industrial_production_per_country_tomorrow
  - change: Exogenous future intensities
    anchor: food_beverages_tobacco() in build_industry_sector_ratios.py
    provenance: scripts/build_industry_sector_ratios.py:food_beverages_tobacco
  - change: Spatial allocation
    anchor: sector_mapping fallback to 'population' in build_industrial_production_per_node.py
      and build_industrial_energy_demand_per_node_today.py
    provenance: scripts/build_industrial_production_per_node.py:sector_mapping; scripts/build_industrial_energy_demand_per_node_today.py:population
  - change: Load placement per carrier
    anchor: add_industry in prepare_sector_network.py
    provenance: scripts/prepare_sector_network.py:add_industry
  data_dependencies:
  - input: JRC-IDEES 2021/2023 EnergyBalance + Industry workbooks (rule retrieve_jrc_idees)
    required_for: today's demand, production index, sector ratios
    availability: exists by default via retrieval; EU27 detail, non-EU27 scaled by
      Eurostat ratios
  - input: Eurostat energy balances
    required_for: non-EU27 country scaling
    availability: exists by default via retrieval
  - input: Clustered population layout
    required_for: population-based spatial key
    availability: built by the workflow
  demand_dimensions:
    driver: JRC-IDEES physical output index x MWh/t sector ratios per country
    spatial: Population key (sector absent from hotmaps sector_mapping)
    temporal: Annual-constant loads (p_set = annual/nhours)
    scenario: planning_horizons drives sector_ratios_fraction_future interpolation;
      production constant across horizons for this sector
---

## pypsa-eur

### Approach

'Food, beverages and tobacco' as an own subsector with a physical output index, country-specific energy intensities per carrier, population-based spatial allocation.

### Mechanism

build_industrial_energy_demand_per_country_today reads JRC-IDEES energy-balance sheet FC_IND_FBT_E per country; build_industrial_production_per_country reads 'Physical output (index)' from the FBT Industry sheet (non-EU27 scaled by Eurostat energy ratios). build_industry_sector_ratios derives future best-in-class intensities (food_beverages_tobacco: ovens, specific process heat, drying and process cooling electrified with measured electric efficiencies, steam processing assigned to biomass); build_industry_sector_ratios_intermediate blends today's country ratios toward these via industry.sector_ratios_fraction_future. Production is unchanged into the future (build_industrial_production_per_country_tomorrow only modifies steel/aluminium/HVC). The sector is not in the hotmaps sector_mapping, so it is distributed to nodes by the population key, multiplied with ratios in build_industrial_energy_demand_per_node, and turned into loads in add_industry as constant exogenous loads ('industry electricity', 'low-temperature heat for industry', 'solid biomass for industry', 'gas for industry').

### Not covered

No sub-processes (dairy vs brewing vs baking are one aggregate) and no production growth lever (production tomorrow = today); no site database for food plants (population proxy only); no process emissions (the sector ratio carries none); no route-switching key like steel's primary fractions; temperature-resolved process heat only with sector.industry_heat.enable, otherwise 'electrify food-industry heat' is only reachable through the exogenous future ratios; loads are annual-constant.
