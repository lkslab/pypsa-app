---
id: light-manufacturing-demand
title: Light manufacturing demand (machinery, transport equipment, textiles, wood)
summary: 'Industrial energy demand of the light-manufacturing family — machinery equipment,
  transport equipment (vehicles), textiles & leather, and wood & wood products — dominated
  by electricity for machine drives plus low/mid-temperature process heat, and how
  it is quantified, located, projected and served in the model.

  '
when_to_use:
- add or change machinery industry demand
- car / vehicle / automotive factory energy
- transport equipment manufacturing load
- textile and leather industry energy
- wood products / sawmill energy demand
- electrify light industry heat
- manufacturing electricity demand
- factory steam demand
- grow manufacturing in a scenario
- decarbonise light industry
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - Process-level activity (foundries, heat treatment, drying, surface treatment)
    rather than whole-subsector aggregates
  - Temperature-banded process heat demand per process
  - Cross-cutting technologies (electric motors, compressed air, steam systems) shared
    across subsectors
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
    provenance: scripts/build_industrial_energy_demand_per_country_today.py:FC_IND_MAC_E;
      scripts/build_industry_sector_ratios.py:machinery_equipment; scripts/build_industry_sector_ratios.py:textiles_and_leather;
      scripts/build_industrial_production_per_node.py:sector_mapping; scripts/prepare_sector_network.py:add_industry
  levers:
  - key: sector.industry
    effect: Master switch for industrial demand incl. the four light-manufacturing
      subsectors.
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
  - variant: Let the model choose how light-industry process heat is supplied (heat
      pumps, e-boilers, biomass, gas, H2)
    rung: L0
    note: 'sector.industry_heat.enable: true (method industry-heat-endogenous): machinery,
      transport equipment, textiles and wood heat split by their rows of data/industry_heat_temperature_shares.csv
      (energyinnovation.org, USDA and IFC sources, mostly below 200 °C) into bands
      with competing supply links — industry-process-heat-endogenous.'
  - variant: Faster/slower efficiency transformation
    rung: L1
    note: industry.sector_ratios_fraction_future per-year values.
  - variant: Change production trajectory (e.g. automotive expansion, textile decline)
    rung: L2
    note: No config key — build_industrial_production_per_country_tomorrow leaves
      these sectors untouched; add scalings for their columns there (small localised
      edit).
  - variant: Change the exogenous future carrier assumption (e.g. steam to hydrogen
      instead of biomass)
    rung: L2
    note: Edit machinery_equipment / transport_equipment / textiles_and_leather /
      wood_and_wood_products in build_industry_sector_ratios.py.
  - variant: Site-based spatial allocation (e.g. car plants)
    rung: L3
    note: Needs a facility dataset plus a sector_mapping entry in build_industrial_production_per_node.py
      / build_industrial_energy_demand_per_node_today.py and a matching key column
      in build_industrial_distribution_key.py.
  where:
  - change: Production trajectory
    anchor: rule build_industrial_production_per_country_tomorrow / its script
    provenance: scripts/build_industrial_production_per_country_tomorrow.py:industrial_production_per_country_tomorrow
  - change: Exogenous future intensities
    anchor: machinery_equipment() / transport_equipment() / textiles_and_leather()
      / wood_and_wood_products() in build_industry_sector_ratios.py
    provenance: scripts/build_industry_sector_ratios.py:machinery_equipment; scripts/build_industry_sector_ratios.py:transport_equipment;
      scripts/build_industry_sector_ratios.py:wood_and_wood_products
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
    driver: JRC-IDEES physical output index per subsector x MWh/t sector ratios per
      country
    spatial: Population key (all four absent from hotmaps sector_mapping)
    temporal: Annual-constant loads (p_set = annual/nhours)
    scenario: planning_horizons drives sector_ratios_fraction_future interpolation;
      production constant across horizons for these sectors
---

## pypsa-eur

### Approach

Four separate subsectors — 'Machinery equipment', 'Transport equipment', 'Textiles and leather', 'Wood and wood products' — each with a physical output index, country-specific energy intensities per carrier, population-based spatial allocation.

### Mechanism

build_industrial_energy_demand_per_country_today reads JRC-IDEES energy-balance sheets FC_IND_MAC_E, FC_IND_TE_E, FC_IND_TL_E and FC_IND_WP_E per country; build_industrial_production_per_country reads 'Physical output (index)' from the MAE/TRE/TEL/WWP Industry sheets (non-EU27 scaled by Eurostat energy ratios). build_industry_sector_ratios derives future best-in-class intensities per subsector (machinery_equipment, transport_equipment: foundries, connection techniques and heat treatment electrified with measured efficiencies, steam to biomass; textiles_and_leather: drying electrified, steam pretreatment/wet processing to biomass; wood_and_wood_products: drying electrified, specific steam processes to biomass); build_industry_sector_ratios_intermediate blends today's ratios toward these via industry.sector_ratios_fraction_future. Production is unchanged into the future (build_industrial_production_per_country_tomorrow only modifies steel/aluminium/HVC). None of the four is in the hotmaps sector_mapping, so they are population-distributed, multiplied with ratios in build_industrial_energy_demand_per_node, and turned into loads in add_industry as constant exogenous loads.

### Not covered

No production growth/decline lever (production tomorrow = today); no site database (population proxy only); no process emissions carried for these subsectors' ratios; no route-switching key like steel's primary fractions and no temperature-resolved process heat — fuel switching is only reachable through the exogenous future ratios; loads are annual-constant.
