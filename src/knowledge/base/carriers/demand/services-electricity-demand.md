---
id: services-electricity-demand
title: Services / commercial electricity demand
summary: Electricity consumption of the tertiary sector (offices, retail, public services)
  — level, profile and how it is separated from other loads.
when_to_use:
- services electricity
- commercial electricity demand
- tertiary sector power
- office/shop electricity load
- public services power demand
- grow commercial demand
- commercial load profile
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_electricity_demand.py:load_timeseries; scripts/build_electricity_demand_base.py:upsample_load;
      scripts/prepare_sector_network.py:electric_heat_supply; scripts/build_energy_totals.py:electricity
      services space
  levers:
  - key: load.scaling_factor
    effect: Scales the whole base load (services cannot be targeted separately).
    default: '1.0'
    provenance: config/config.default.yaml:scaling_factor; scripts/add_electricity.py:attach_load
  - key: load.distribution_key
    effect: GDP vs population weights in nodal allocation — GDP weight is the closest
      proxy to services activity.
    default: '{gdp: 0.6, population: 0.4}'
    provenance: config/config.default.yaml:distribution_key; scripts/build_electricity_demand_base.py:nuts3_distribution_keys
  boundary:
  - variant: Scale total load
    rung: L0
    note: load.scaling_factor.
  - variant: Carve out an explicit services electricity load
    rung: L3
    note: JRC 'electricity services' totals are already in energy_totals/pop-weighted
      totals; code a load + base-load subtraction in prepare_sector_network following
      the electric-heating subtraction pattern, plus a services profile as new data.
  - variant: Services growth trajectory
    rung: L2
    note: No per-sector scaling hook exists; add one in attach_load or prepare_sector_network.
  - variant: Sub-sector commercial detail
    rung: L5
    note: Requires new end-use data and load structure.
  where:
  - change: Base load pipeline
    anchor: rules build_electricity_demand / build_electricity_demand_base + add_electricity.attach_load
    provenance: rules/build_electricity.smk:build_electricity_demand_base; scripts/add_electricity.py:attach_load
  - change: Services electricity totals (for carving)
    anchor: scripts/build_energy_totals.py:idees_per_country ('electricity services')
    provenance: scripts/build_energy_totals.py:electricity services space
  - change: Existing subtraction pattern to imitate
    anchor: scripts/prepare_sector_network.py:build_heat_demand (electric_heat_supply
      subtraction)
    provenance: scripts/prepare_sector_network.py:build_heat_demand
  data_dependencies:
  - input: Historical national load (ENTSO-E/OPSD/NESO + synthetic)
    required_for: Base time series containing services demand
    availability: retrieved by default
  - input: JRC-IDEES Tertiary electricity totals
    required_for: Any services carve-out
    availability: exists by default (energy_totals), Europe only
  demand_dimensions:
    driver: Implicit within historical national load; JRC 'electricity services' totals
      available but unused for loads
    spatial: Energy-atlas / NUTS3 GDP-pop distribution keys (sector-agnostic)
    temporal: Measured hourly national profiles
    scenario: load.scaling_factor only
---

## pypsa-eur

### Approach

NOT a distinct load. Services electricity is contained in the whole-system historical national load (ENTSO-E/OPSD/NESO merged in build_electricity_demand, distributed to nodes in build_electricity_demand_base, attached with load.scaling_factor). In the sector workflow the base loads get carrier 'electricity'; electric services heating is subtracted via the 'electricity services space/water' totals in build_heat_demand, and industry electricity is scaled out in add_industry — the remainder implicitly contains services electricity. JRC-IDEES provides 'electricity services' totals in build_energy_totals but no separate network load is built from them.

### Mechanism

rules build_electricity_demand / build_electricity_demand_base -> add_electricity: attach_load; prepare_sector_network: build_heat_demand (electric services heating subtraction).

### Not covered

No residential/services split, no commercial load profile, no sub-sector detail; the energy-atlas / NUTS3 GDP-pop distribution keys do not distinguish sectors.
