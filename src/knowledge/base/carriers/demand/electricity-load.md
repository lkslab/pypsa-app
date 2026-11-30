---
id: electricity-load
title: Baseline electricity load
summary: The exogenous hourly electricity demand time series attached to the network's
  AC buses — where the country-level profile comes from, how it is scaled, and how
  it lands on nodes as Load components.
when_to_use:
- electricity demand / load time series
- how much power does the country consume in the model
- change / scale the electricity load
- use a different demand dataset or demand year
- load profile looks wrong / too high / too low
- add a big new consumer (data center, factory, desalination plant) to the grid
- hourly demand curve
- where does the load data come from
- 'known in pypsa-eur as: Electric load, electric demand, electricity'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: rules/build_electricity.smk:rule build_electricity_demand ; scripts/build_electricity_demand.py:manual_adjustment
      ; scripts/build_electricity_demand.py:fill_large_gaps ; scripts/add_electricity.py:def
      attach_load
  levers:
  - key: load.scaling_factor
    effect: Uniform multiplier applied to the nodal load in attach_load (load *= scaling).
    default: '1.0'
    provenance: config/config.default.yaml:scaling_factor ; scripts/add_electricity.py:def
      attach_load
  - key: load.fixed_year
    effect: If set to a year, that demand year is used and reindexed onto the snapshot
      year (decouples demand year from weather year); false uses the snapshot window.
    default: 'false'
    provenance: config/config.default.yaml:fixed_year ; scripts/build_electricity_demand.py:fixed_year
  - key: load.fill_gaps.enable
    effect: Toggles interpolation of small gaps (interpolate_limit hours) and week-shift
      copying of large gaps (time_shift_for_large_gaps).
    default: 'true'
    provenance: config/config.default.yaml:fill_gaps ; scripts/build_electricity_demand.py:fill_large_gaps
  - key: load.supplement_synthetic
    effect: Fills remaining missing data with the retrieved synthetic (ML-modelled)
      load series.
    default: 'true'
    provenance: config/config.default.yaml:supplement_synthetic ; scripts/build_electricity_demand.py:synthetic_load
  - key: load.manual_adjustments
    effect: Applies the hardcoded per-country outlier removals and time-slice copies
      in manual_adjustment.
    default: 'true'
    provenance: config/config.default.yaml:manual_adjustments ; scripts/build_electricity_demand.py:manual_adjustment
  - key: load.substation_only
    effect: Restricts load allocation to regions of buses tagged substation_lv in
      the base network.
    default: 'true'
    provenance: config/config.default.yaml:substation_only ; scripts/build_electricity_demand_base.py:substation_only
  boundary:
  - variant: Scale electricity demand (e.g. electrification uplift)
    rung: L0
    note: load.scaling_factor — but it is a single uniform factor, not per-country.
  - variant: Use one fixed demand year across weather years
    rung: L0
    note: 'load.fixed_year: 2019 etc.'
  - variant: Per-country scaling
    rung: L2
    note: No per-country dict exists (unlike pypsa-earth); smallest edit is scaling
      columns in build_electricity_demand.py or the load DataFrame in attach_load.
  - variant: Supply your own country demand time series
    rung: L3
    note: Replace/patch resources/electricity_demand.csv (UTC index x ISO-2 columns)
      between build_electricity_demand and build_electricity_demand_base.
  - variant: Add a single large consumer (data center, desalination) at a bus
    rung: L2
    note: No hook; add a Load in attach_load (add_electricity.py) or edit the nodal
      netCDF resources/electricity_demand_simplified.nc (rule build_electricity_demand_base)
      or the clustered resources/electricity_demand.nc (rule cluster_electricity_demand).
  - variant: Endogenous demand growth / elasticity
    rung: L5
    note: Load is exogenous p_set throughout; price-responsive demand needs new component
      logic.
  where:
  - change: Gap-filling / source merging / demand-year selection
    anchor: scripts/build_electricity_demand.py (rule build_electricity_demand)
    provenance: scripts/build_electricity_demand.py:repeat_years
  - change: Country-to-node disaggregation
    anchor: scripts/build_electricity_demand_base.py function upsample_load (rule
      build_electricity_demand_base)
    provenance: scripts/build_electricity_demand_base.py:upsample_load
  - change: Load attachment and scaling (place to add a bespoke Load)
    anchor: scripts/add_electricity.py function attach_load
    provenance: scripts/add_electricity.py:def attach_load
  data_dependencies:
  - input: OPSD / ENTSO-E / NESO hourly country load CSVs
    required_for: The measured base series
    availability: exists by default (retrieve_electricity_demand_* rules)
  - input: Synthetic electricity demand CSV
    required_for: supplement_synthetic gap filling (not available for UA, MD, XK,
      CY, MT)
    availability: exists by default (rule retrieve_synthetic_electricity_demand)
  - input: JRC ENERGY atlas raster, GB DESNZ consumption workbook, NUTS3 shapes
    required_for: Nodal disaggregation (see demand-spatial-disaggregation)
    availability: exists by default (retrieve rules)
  demand_dimensions:
    driver: Measured national consumption (ENTSO-E/OPSD/NESO), synthetic fill; magnitude
      tuned by load.scaling_factor
    spatial: Energy-atlas raster (EU27) > GB local-authority statistics > NUTS3 GDP/pop
      key (load.distribution_key)
    temporal: Actual metered hourly profiles of the chosen years; load.fixed_year
      decouples demand from weather year
    scenario: None built in for electricity-only runs — a single scaling_factor; sector
      pathway machinery lives elsewhere
---

## pypsa-eur

### Approach

Rule build_electricity_demand stitches measured hourly country load 2010-2025 from three sources (ENTSO-E, OPSD, GB NESO; entsoe.combine_first(opsd).combine_first(neso)), fills small gaps by linear interpolation and large gaps by copying week-shifted time slices (fill_large_gaps), applies hardcoded per-country manual fixes (manual_adjustment) plus template-year fills for UA/MD/AL/BA/XK/MK/CY, and optionally supplements remaining holes with a synthetic machine-learning demand series. Rule build_electricity_demand_base disaggregates the country series to the simplified bus regions (upsample_load, electricity_demand_simplified.nc); rule cluster_electricity_demand maps that onto the clustered buses (electricity_demand.nc, new at a6c45e5); attach_load in add_electricity.py, called from compose_network, multiplies by load.scaling_factor and adds the Load components.

### Mechanism

The gap-filling pipeline is driven entirely by the load: config block (fill_gaps.enable, fill_gaps.interpolate_limit, fill_gaps.time_shift_for_large_gaps, manual_adjustments, supplement_synthetic — the synthetic file comes from rule retrieve_synthetic_electricity_demand). load.fixed_year lets one demand year be reused regardless of the weather snapshots (reindexed onto the snapshot year). An assert stops the workflow if any NaNs survive.

### Not covered

Historical/measured demand only — there is no built-in projection of future electricity demand for the electricity-only workflow (only the uniform load.scaling_factor); no explicit data-center or desalination demand category (neither string occurs in scripts or config); demand is inelastic p_set. Sector-coupled runs add electrified heat/transport/ industry demand on top of this base via separate rules, not via this one.
