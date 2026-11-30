---
id: residential-electricity-demand
title: Residential electricity demand (appliances and lighting)
summary: Household electricity consumption excluding (or including, model-dependent)
  electric heating — level, profile and nodal allocation.
when_to_use:
- residential electricity
- household electricity demand
- appliance and lighting load
- domestic power consumption
- grow household demand
- electrification of households
- residential load profile
- scale electricity demand by country
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_electricity_demand.py:load_timeseries; scripts/build_electricity_demand_base.py:upsample_load;
      scripts/add_electricity.py:attach_load; scripts/prepare_sector_network.py:electric_heat_supply;
      scripts/prepare_sector_network.py:current electricity
  levers:
  - key: load.scaling_factor
    effect: Uniform scaling of the whole base electricity load.
    default: '1.0'
    provenance: config/config.default.yaml:scaling_factor; scripts/add_electricity.py:attach_load
  - key: load.distribution_key
    effect: GDP vs population weights for NUTS3-based nodal allocation.
    default: '{gdp: 0.6, population: 0.4}'
    provenance: config/config.default.yaml:distribution_key; scripts/build_electricity_demand_base.py:nuts3_distribution_keys
  - key: load.supplement_synthetic
    effect: Fills countries/periods missing from historical data with synthetic load.
    default: 'true'
    provenance: config/config.default.yaml:supplement_synthetic; scripts/build_electricity_demand.py:supplement_synthetic
  - key: load.fixed_year
    effect: Pins the demand year instead of following weather-year snapshots.
    default: 'false'
    provenance: config/config.default.yaml:fixed_year; scripts/build_electricity_demand.py:fixed_year
  boundary:
  - variant: Scale total electricity demand
    rung: L0
    note: load.scaling_factor (whole system — cannot target residential only).
  - variant: Change nodal allocation weights
    rung: L0
    note: load.distribution_key gdp/population.
  - variant: Carve out an explicit residential electricity load
    rung: L3
    note: 'The JRC-IDEES ''electricity residential'' totals already flow through build_energy_totals
      / pop_weighted_energy_totals; a new load plus a subtraction from the base load
      must be coded in prepare_sector_network (pattern: the electric-heating subtraction
      in build_heat_demand), with a residential profile as new data.'
  - variant: Residential demand growth per scenario year
    rung: L2
    note: No per-sector growth mechanism; the base load is historical. A scaling hook
      would go into attach_load or prepare_sector_network.
  - variant: Appliance end-use detail
    rung: L5
    note: Nothing in the repo; needs end-use data and new component logic.
  where:
  - change: National load time series
    anchor: rule build_electricity_demand -> scripts/build_electricity_demand.py
    provenance: rules/build_electricity.smk:build_electricity_demand
  - change: Nodal distribution
    anchor: rule build_electricity_demand_base -> scripts/build_electricity_demand_base.py:upsample_load
    provenance: rules/build_electricity.smk:build_electricity_demand_base
  - change: Subtractions that reveal the implicit residential remainder
    anchor: scripts/prepare_sector_network.py:build_heat_demand (electric heating)
      and add_industry ('current electricity')
    provenance: scripts/prepare_sector_network.py:build_heat_demand; scripts/prepare_sector_network.py:current
      electricity
  - change: Residential electricity totals (unused for loads, available for carving)
    anchor: scripts/build_energy_totals.py:idees_per_country ('electricity residential')
    provenance: scripts/build_energy_totals.py:electricity residential
  data_dependencies:
  - input: ENTSO-E / OPSD / NESO historical load + synthetic supplement
    required_for: Base national time series
    availability: retrieved by default
  - input: NUTS3 shapes with GDP/population, energy-atlas raster, GB DESNZ data
    required_for: Nodal distribution keys
    availability: retrieved by default, Europe only
  - input: JRC-IDEES residential electricity totals
    required_for: Any residential carve-out
    availability: exists by default (in energy_totals), Europe only
  demand_dimensions:
    driver: Historical national electricity consumption (ENTSO-E/OPSD/NESO); residential
      share implicit
    spatial: Energy-atlas raster / GB DESNZ / NUTS3 0.6*GDP + 0.4*pop distribution
      keys to clustered nodes
    temporal: Measured hourly national profiles for the snapshot years
    scenario: load.scaling_factor only; no per-sector residential trajectory out of
      the box
---

## pypsa-eur

### Approach

NOT a distinct load. Residential electricity sits inside the whole-system historical national load: build_electricity_demand merges ENTSO-E, OPSD and NESO time series (entsoe.combine_first(opsd).combine_first(neso)), optionally supplemented with synthetic data, and build_electricity_demand_base distributes it to nodes by distribution keys (energy-atlas raster where available, GB DESNZ sub-national consumption, else NUTS3 GDP/population weights); attach_load applies load.scaling_factor. All base loads carry carrier 'electricity' (set in attach_load); electric heating is then subtracted in build_heat_demand (using JRC 'electricity residential space/water' totals) and today's industrial electricity is scaled out in add_industry — what remains implicitly contains residential appliance/lighting electricity but is never labelled residential.

### Mechanism

rules build_electricity_demand -> build_electricity_demand_base -> add_electricity: attach_load (carrier 'electricity'); prepare_sector_network: build_heat_demand (electric-heat subtraction), add_industry (industry-electricity subtraction).

### Not covered

No residential/services split of the electric load, no appliance end uses, no residential-specific profile; JRC-IDEES columns 'electricity residential' exist in the energy totals but are not used to build a separate network load.
