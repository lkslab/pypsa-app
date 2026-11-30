---
id: aluminium-nonferrous-demand
title: Aluminium & non-ferrous metals demand
summary: 'Energy demand of non-ferrous metallurgy — alumina refining, primary aluminium
  smelting (electrolysis), secondary (recycled) aluminium, and other non-ferrous metals
  (copper, zinc, lead) — an electricity-dominated industry with smelter process emissions.

  '
when_to_use:
- add aluminium industry / smelter demand
- primary vs secondary (recycled) aluminium share
- alumina refinery energy
- non-ferrous metals sector, copper, zinc, lead
- aluminium electrolysis electricity demand
- smelters as flexible/interruptible load
- aluminium production tonnage scenarios
- PFC / smelting process emissions
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - primary vs secondary aluminium as separate processes with tonnage drivers — mirrored
    by pypsa-eur's Al_primary_fraction and JRC primary/secondary sheets
  - alumina refining as an upstream process with its own (thermal) energy demand distinct
    from electrolysis
  - copper/zinc primary and secondary treated as own processes (folded into one Other
    non-ferrous metals product in pypsa-eur)
  sources:
  - https://www.forecast-model.eu/forecast-en/content/methodology.php
  - https://www.sciencedirect.com/science/article/pii/S2211467X18300890
  - https://github.com/fraunhofer-isi/forecast-sites
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_industrial_production_per_country.py:Alumina production
      (kt);scripts/build_industrial_production_per_country_tomorrow.py:al_primary_fraction;scripts/build_industry_sector_ratios.py:def
      non_ferrous_metals;scripts/build_industry_sector_ratios.py:Aluminium electrolysis
      (smelting);scripts/build_industrial_energy_demand_per_country_today.py:FC_IND_NFM_PA_E;scripts/build_industrial_production_per_node.py:sector_mapping;scripts/prepare_sector_network.py:def
      add_industry
  levers:
  - key: industry.Al_primary_fraction
    effect: Fraction of aluminium from primary smelting per planning horizon; remainder
      becomes secondary (recycled) production.
    default: '{2020: 0.4, ..., 2050: 0.2}'
    provenance: config/config.default.yaml:Al_primary_fraction;scripts/build_industrial_production_per_country_tomorrow.py:al_primary_fraction
  - key: industry.sector_ratios_fraction_future
    effect: Interpolation from today's country-specific MWh/t toward best-in-class
      ratios for all NFM products.
    default: '{2020: 0.0, ..., 2050: 1.0}'
    provenance: config/config.default.yaml:sector_ratios_fraction_future;scripts/build_industry_sector_ratios_intermediate.py:fraction_future
  - key: industry.reference_year
    effect: JRC year for NFM tonnage and today's intensities.
    default: '2023'
    provenance: config/config.default.yaml:reference_year;scripts/build_industrial_production_per_country.py:reference_year
  - key: industry.hotmaps_locate_missing
    effect: Geocode hotmaps sites lacking coordinates — improves non-ferrous siting
      completeness.
    default: 'false'
    provenance: config/config.default.yaml:hotmaps_locate_missing;scripts/build_industrial_distribution_key.py:hotmaps_locate_missing
  boundary:
  - variant: more recycled aluminium
    rung: L0
    note: industry.Al_primary_fraction per-year dict.
  - variant: faster efficiency improvement
    rung: L0
    note: industry.sector_ratios_fraction_future.
  - variant: endogenous fuel choice for NFM process heat
    rung: L0
    note: 'sector.industry_heat.enable: true (method industry-heat-endogenous): alumina
      (100% heat500+, JRC-IDEES row of the shares file), primary and secondary aluminium
      and other non-ferrous heat split into bands with competing supply links; smelting
      electricity stays electricity at today''s intensity — industry-process-heat-endogenous.'
  - variant: scale total aluminium production volume
    rung: L3
    note: no config factor — override resources/industrial_production_per_country.csv
      aluminium columns.
  - variant: change smelting electricity intensity assumptions
    rung: L2
    note: non_ferrous_metals() JRC slicing in build_industry_sector_ratios.py.
  - variant: smelter siting from a plant tracker instead of hotmaps
    rung: L4
    note: needs a new retrieve rule + a prepare_* database function in build_industrial_distribution_key.py
      analogous to prepare_gem_steel_database.
  - variant: interruptible smelter demand response
    rung: L5
    note: loads are constant p_set; flexibility requires bespoke components/constraints.
  where:
  - change: primary/secondary aluminium reallocation
    anchor: scripts/build_industrial_production_per_country_tomorrow.py (Al block)
    provenance: scripts/build_industrial_production_per_country_tomorrow.py:al_primary_fraction
  - change: per-tonne NFM intensities and smelter process emissions
    anchor: scripts/build_industry_sector_ratios.py:non_ferrous_metals
    provenance: scripts/build_industry_sector_ratios.py:def non_ferrous_metals
  - change: NFM tonnage extraction
    anchor: scripts/build_industrial_production_per_country.py (NFM fields)
    provenance: scripts/build_industrial_production_per_country.py:Other non-ferrous
      metals (kt lead eq.)
  - change: siting (hotmaps Non-ferrous metals)
    anchor: scripts/build_industrial_production_per_node.py:sector_mapping + build_industrial_distribution_key
    provenance: scripts/build_industrial_production_per_node.py:sector_mapping;rules/build_sector.smk:rule
      build_industrial_distribution_key
  data_dependencies:
  - input: JRC-IDEES NFM Industry + EnergyBalance sheets
    required_for: tonnage and intensities per product
    availability: must be built (retrieved); EU27 native, non-EU27 Eurostat-scaled
  - input: hotmaps industrial sites (Non-ferrous metals subsector)
    required_for: nodal distribution
    availability: must be built (retrieved); population fallback
  demand_dimensions:
    driver: kt/a per product (alumina, Al primary, Al secondary, other NFM in lead
      eq.) times MWh/t ratios
    spatial: hotmaps Non-ferrous metals emission keys; population fallback
    temporal: annual-constant loads
    scenario: Al_primary_fraction and sector_ratios_fraction_future per-horizon dicts
      via {planning_horizons}
---

## pypsa-eur

### Approach

Four separate non-ferrous products with kt/a tonnage per country from the JRC-IDEES NFM sheet — Alumina production, Aluminium primary production, Aluminium secondary production, Other non-ferrous metals — a future primary/secondary aluminium reallocation via Al_primary_fraction per horizon, per-tonne intensities (alumina high-enthalpy heat on methane, smelting electrolysis electricity, secondary route fully electrified, primary-route process emissions).

### Mechanism

build_industrial_production_per_country reads NFM fields "Alumina production (kt)", "Aluminium - primary production", "Aluminium - secondary production", "Other non-ferrous metals (kt lead eq.)"; build_industrial_production_per_country_tomorrow scales the primary column by Al_primary_fraction (fraction_persistent_primary) and moves the rest to secondary; build_industry_sector_ratios:non_ferrous_metals derives MWh/t (Aluminium electrolysis (smelting) electricity, alumina high-enthalpy heat to methane, electrified processing/finishing) and tCO2/t process emissions for the primary route; today's energy from JRC energy-balance sheets FC_IND_NFM_AM_E / FC_IND_NFM_PA_E / FC_IND_NFM_SA_E / FC_IND_NFM_OM_E; siting via the hotmaps "Non-ferrous metals" subsector (sector_mapping in build_industrial_production_per_node); prepare_sector_network:add_industry places the electricity/gas/heat loads and process emissions as annual-constant exogenous carrier demands.

### Not covered

Alumina and other-NFM production volumes are frozen at the reference year (only the aluminium primary/secondary split has a tomorrow transformation); no scrap availability constraint; no inert-anode or smelter-flexibility representation (loads are constant); no dedicated aluminium plant tracker — hotmaps emissions decide siting.
