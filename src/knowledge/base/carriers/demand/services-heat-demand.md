---
id: services-heat-demand
title: Services / commercial buildings heat demand
summary: Space and water heating demand of the tertiary sector (offices, shops, schools,
  hospitals).
when_to_use:
- services heating
- commercial building heat
- tertiary sector heat demand
- office/shop/school heating
- public buildings energy
- non-residential building heat
- commercial hot water
- 'known in pypsa-eur as: services rural heat, services urban decentral heat'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_energy_totals.py:total services space; scripts/prepare_sector_network.py:build_heat_demand;
      scripts/definitions/heat_system.py:SERVICES_RURAL; scripts/prepare_sector_network.py:retro_endogen
  levers:
  - key: sector.reduce_space_heat_exogenously
    effect: Scales services space heat together with residential.
    default: 'true'
    provenance: config/config.default.yaml:reduce_space_heat_exogenously; scripts/prepare_sector_network.py:reduce_space_heat_exogenously
  - key: sector.reduce_space_heat_exogenously_factor
    effect: Per-year reduction dict shared by both sectors.
    default: '{2020: 0.1, ..., 2050: 0.29}'
    provenance: config/config.default.yaml:reduce_space_heat_exogenously_factor; scripts/prepare_sector_network.py:reduce_space_heat_exogenously_factor
  - key: sector.retrofitting.retro_endogen
    effect: Endogenous retrofit generators also on services heat buses.
    default: 'false'
    provenance: config/config.default.yaml:retro_endogen; scripts/prepare_sector_network.py:retro_endogen
  - key: sector.district_heating.potential
    effect: Shifts urban services heat into 'urban central'.
    default: '0.6'
    provenance: config/config.default.yaml:district_heating; scripts/prepare_sector_network.py:heat_demand_weighting
  - key: energy.energy_totals_year
    effect: JRC/Eurostat year for services totals.
    default: '2023'
    provenance: config/config.default.yaml:energy_totals_year; rules/build_sector.smk:energy_totals_year
  boundary:
  - variant: Scale services space heat per horizon
    rung: L0
    note: Shared reduce_space_heat_exogenously_factor dict (services-only factor is
      L2 — split the sectors loop).
  - variant: Services-only reduction factor
    rung: L2
    note: The loop in prepare_sector_network applies one dE to both sectors; key it
      by sector.
  - variant: Different services profile
    rung: L3
    note: Edit services columns of data/heat_load_profile_BDEW.csv.
  - variant: Floor-area or employment-based spatial allocation
    rung: L3
    note: build_population_weighted_energy_totals distributes by population; an alternative
      key needs a new data layer plus a small change there (L2 code + L3 data).
  - variant: Services sub-sector detail
    rung: L5
    note: JRC Tertiary sheets carry more detail than is extracted, but network-side
      sub-loads and carriers do not exist.
  where:
  - change: Services annual totals (JRC 'Space heating' / 'Hot water')
    anchor: scripts/build_energy_totals.py:idees_per_country (tertiary block)
    provenance: scripts/build_energy_totals.py:Hot water
  - change: Scaling and electric-heat subtraction
    anchor: scripts/prepare_sector_network.py:build_heat_demand
    provenance: scripts/prepare_sector_network.py:electric_heat_supply
  - change: Heat-system placement
    anchor: scripts/prepare_sector_network.py:add_heat + HeatSystem enum
    provenance: scripts/definitions/heat_system.py:SERVICES_URBAN_DECENTRAL
  - change: Spatial allocation key
    anchor: rule build_population_weighted_energy_totals
    provenance: rules/build_sector.smk:build_population_weighted_energy_totals
  data_dependencies:
  - input: JRC-IDEES Tertiary sheets (SER_hh_fec) + Eurostat FC_OTH_CP_E
    required_for: Services heat totals and efficiencies
    availability: exists by default (retrieved), Europe only
  - input: Weather cutout + population layouts
    required_for: Shape and allocation
    availability: must be built
  demand_dimensions:
    driver: JRC-IDEES Tertiary 'Space heating'/'Hot water' per country x services
      heating efficiency
    spatial: Population-weighted (no services-specific proxy); HeatSystem split by
      urban/district-heat fractions
    temporal: Degree-days x BDEW services intraday profile (space); intraday only
      (water)
    scenario: Shared reduce_space_heat_exogenously_factor per-year dict; retrofit
      optional
---

## pypsa-eur

### Approach

Services space and water heat loads on 'services rural' and 'services urban decentral' buses and inside the mixed 'urban central' load, via the HeatSystem enum (SERVICES_RURAL, SERVICES_URBAN_DECENTRAL). Same pipeline as residential: daily degree-days, BDEW services intraday columns, scaling to population-weighted 'total services space' / 'total services water' from JRC-IDEES Tertiary sheets (SER_hh_fec rows 'Space heating' and 'Hot water', Eurostat fills) times services heating efficiencies; electric services heating is subtracted from the base electricity load. The exogenous space-heat reduction applies to services as well. Endogenous retrofit covers services buildings too (retro_data indexed country x sector including 'services'; 'urban central' uses the combined 'tot' weighting).

### Mechanism

rules build_daily_heat_demand / build_hourly_heat_demand -> prepare_sector_network: build_heat_demand + add_heat looping over HeatSystem; totals via build_energy_totals (JRC Tertiary) and build_population_weighted_energy_totals.

### Not covered

No services sub-branches; no services cooling; residential heat DSM explicitly excludes the pure services heat systems (only RESIDENTIAL_* and URBAN_CENTRAL get DSM stores); population (not floor area or employment) is the spatial proxy.
