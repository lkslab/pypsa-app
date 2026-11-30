---
id: residential-space-heating-demand
title: Residential space heating demand
summary: The heat demand of households for keeping buildings warm — annual level,
  weather-driven profile and allocation to heat systems.
when_to_use:
- residential space heating
- household heating demand
- home heating
- building heat demand
- heating degree day demand
- how much heat do homes need
- space heat load profile
- increase/decrease residential heating demand
- heating in a warm/cold country
- 'known in pypsa-eur as: Heat load, heat, heat demand, rural heat, residential rural
  heat, decentral heat, residential urban decentral heat'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_daily_heat_demand.py:cutout.heat_demand; scripts/build_hourly_heat_demand.py:intraday_profiles;
      scripts/prepare_sector_network.py:build_heat_demand; scripts/build_heat_totals.py:approximate_heat_demand;
      scripts/definitions/heat_system.py:class HeatSystem
  levers:
  - key: sector.reduce_space_heat_exogenously
    effect: Enables exogenous space-heat reduction (on by default).
    default: 'true'
    provenance: config/config.default.yaml:reduce_space_heat_exogenously; scripts/prepare_sector_network.py:reduce_space_heat_exogenously
  - key: sector.reduce_space_heat_exogenously_factor
    effect: Per-year dict of per-unit space-heat reduction (EU calculator LTS trajectory),
      resolved via get(..., investment_year).
    default: '{2020: 0.1, ..., 2050: 0.29}'
    provenance: config/config.default.yaml:reduce_space_heat_exogenously_factor; scripts/prepare_sector_network.py:reduce_space_heat_exogenously_factor
  - key: sector.retrofitting.retro_endogen
    effect: Adds endogenous retrofit generators on heat buses (cost-optimal insulation
      vs supply, per country x sector x strength).
    default: 'false'
    provenance: config/config.default.yaml:retro_endogen; scripts/prepare_sector_network.py:retro_endogen
  - key: sector.retrofitting.cost_factor
    effect: Scales retrofit capital costs.
    default: '1.0'
    provenance: config/config.default.yaml:cost_factor; scripts/prepare_sector_network.py:cost_factor
  - key: sector.district_heating.potential
    effect: Maximum urban fraction servable by district heating (moves residential
      demand into urban central).
    default: '0.6'
    provenance: config/config.default.yaml:district_heating; scripts/prepare_sector_network.py:heat_demand_weighting
  - key: energy.energy_totals_year
    effect: JRC-IDEES/Eurostat year the annual energy totals are taken from.
    default: '2023'
    provenance: config/config.default.yaml:energy_totals_year; rules/build_sector.smk:energy_totals_year
  - key: sector.residential_heat.dsm.enable
    effect: Adds thermal-mass DSM Stores on residential heat buses (see building-heat-dsm
      carrier card).
    default: 'false'
    provenance: config/config.default.yaml:residential_heat; scripts/prepare_sector_network.py:residential_heat
  boundary:
  - variant: Scale space heat demand per planning horizon
    rung: L0
    note: reduce_space_heat_exogenously_factor per-year dict is already active by
      default.
  - variant: Endogenous retrofit
    rung: L0
    note: Flip sector.retrofitting.retro_endogen; rule build_retro_cost supplies the
      cost/saving curves from shipped TABULA/hotmaps data.
  - variant: Different retrofit strength steps
    rung: L2
    note: The insulation-thickness list l_strength is hardcoded in scripts/build_retro_cost.py,
      not a config key.
  - variant: Replace intraday profile
    rung: L3
    note: Swap data/heat_load_profile_BDEW.csv keeping column names ('residential
      space weekday' etc.).
  - variant: Different demand-level source than JRC-IDEES/Eurostat
    rung: L3
    note: Provide alternative energy_totals/heat_totals csv rows; build_heat_totals
      regresses space heat on HDD per country for non-IDEES weather years.
  - variant: Country outside Europe
    rung: L4
    note: Energy-totals chain (JRC-IDEES, Eurostat, Swiss balances) and NUTS3 spatial
      data are Europe-specific; new data plumbing and rule inputs required.
  where:
  - change: Daily degree-day shape
    anchor: rule build_daily_heat_demand -> scripts/build_daily_heat_demand.py
    provenance: rules/build_sector.smk:build_daily_heat_demand; scripts/build_daily_heat_demand.py:heat_demand
  - change: Hourly profile (BDEW intraday)
    anchor: rule build_hourly_heat_demand -> scripts/build_hourly_heat_demand.py
    provenance: rules/build_sector.smk:build_hourly_heat_demand; scripts/build_hourly_heat_demand.py:intraday_profiles
  - change: Annual totals (JRC-IDEES residential 'Space heating')
    anchor: scripts/build_energy_totals.py:idees_per_country + build_heat_totals HDD
      regression
    provenance: scripts/build_energy_totals.py:idees_per_country; scripts/build_heat_totals.py:approximate_heat_demand
  - change: Scaling, efficiency multiplication and electric-heat subtraction
    anchor: scripts/prepare_sector_network.py:build_heat_demand
    provenance: scripts/prepare_sector_network.py:electric_heat_supply
  - change: Load placement per heat system
    anchor: scripts/prepare_sector_network.py:add_heat + HeatSystem.heat_demand_weighting
    provenance: scripts/prepare_sector_network.py:add_heat; scripts/definitions/heat_system.py:heat_demand_weighting
  - change: Retrofit supply curve
    anchor: rule build_retro_cost + retro_endogen block in add_heat
    provenance: rules/build_sector.smk:build_retro_cost; scripts/build_retro_cost.py:l_strength
  data_dependencies:
  - input: JRC-IDEES residential sheets (RES_hh_fec 'Space heating') + Eurostat balances
    required_for: Annual space heat totals and heating efficiencies
    availability: exists by default (retrieved), Europe only
  - input: Weather cutout + population layout
    required_for: Degree-day shape and nodal allocation
    availability: must be built (or retrieved)
  - input: data/heat_load_profile_BDEW.csv
    required_for: Intraday shape
    availability: exists by default
  - input: data/retro/* (TABULA, hotmaps building stock, cost data)
    required_for: Endogenous retrofit
    availability: exists by default, Europe only
  demand_dimensions:
    driver: JRC-IDEES/Eurostat 'total residential space' per country (energy.energy_totals_year),
      extended over weather years by HDD regression; times country heating efficiency
    spatial: Population-weighted to clustered regions (build_population_weighted_energy_totals);
      split across HeatSystem buses by urban/district-heat fractions
    temporal: Daily heating degree-days (atlite) x BDEW intraday weekday/weekend profiles
    scenario: reduce_space_heat_exogenously_factor per-year dict; optional endogenous
      retrofit; district_heating.progress per-year dict
---

## pypsa-eur

### Approach

Hourly residential space heat loads on the HeatSystem buses (residential rural, residential urban decentral, urban central). Rule build_daily_heat_demand converts cutout temperature to daily heating-degree-day demand weighted by population; rule build_hourly_heat_demand multiplies by BDEW intraday profiles (data/heat_load_profile_BDEW.csv). In prepare_sector_network, build_heat_demand normalises the shape and scales to population-weighted annual totals 'total residential space' (JRC-IDEES / Eurostat via build_energy_totals, extended to all weather years by an HDD regression in build_heat_totals) multiplied by country heating efficiencies (final energy -> useful heat, build_heating_efficiencies). Electric space heating is subtracted from the base electricity load. add_heat places the loads per HeatSystem using heat_demand_weighting (urban fraction, district-heat fraction). Endogenous retrofit (retro_endogen) and residential heat DSM are available as options.

### Mechanism

rule build_daily_heat_demand -> rule build_hourly_heat_demand -> rule prepare_sector_network: build_heat_demand + add_heat (HeatSystem enum in scripts/definitions/heat_system.py); annual totals from rules build_energy_totals / build_heat_totals / build_population_weighted_energy_totals.

### Not covered

No space cooling; no explicit building-stock vintages beyond the retrofit cost curves; intraday profiles are German BDEW applied to all countries; demand level is tied to JRC-IDEES/Eurostat coverage (Europe only).
