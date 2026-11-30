---
id: residential-water-heating-demand
title: Residential water heating demand
summary: Household energy demand for domestic hot water — weather-independent level
  with an intraday usage profile.
when_to_use:
- domestic hot water
- residential water heating
- hot water demand
- sanitary hot water
- water heater load
- shower/bath energy use
- split space vs water heating
- solar water heaters for households
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_hourly_heat_demand.py:intraday_profiles; scripts/prepare_sector_network.py:build_heat_demand;
      scripts/build_energy_totals.py:total residential water
  levers:
  - key: energy.energy_totals_year
    effect: Year of the JRC-IDEES/Eurostat totals that set the hot-water level.
    default: '2023'
    provenance: config/config.default.yaml:energy_totals_year; rules/build_sector.smk:energy_totals_year
  - key: sector.ttes
    effect: Water-tank storage on heat buses (shared with space heating).
    default: 'true'
    provenance: config/config.default.yaml:ttes; scripts/prepare_sector_network.py:ttes
  - key: sector.solar_thermal
    effect: Solar thermal collectors on heat buses.
    default: 'true'
    provenance: config/config.default.yaml:solar_thermal; scripts/prepare_sector_network.py:solar_thermal
  boundary:
  - variant: Change hot-water demand level
    rung: L3
    note: No dedicated config scalar; the level comes from JRC-IDEES 'Water heating'
      — override energy_totals/pop_weighted_energy_totals data.
  - variant: Peaked hot-water intraday profile
    rung: L3
    note: Edit 'residential water weekday/weekend' columns of data/heat_load_profile_BDEW.csv.
  - variant: Scale water heating exogenously (like space heat)
    rung: L2
    note: Mirror the reduce_space_heat_exogenously block in prepare_sector_network
      for '<sector> water' columns.
  - variant: Separate hot-water carrier with dedicated technologies
    rung: L5
    note: add_heat merges water+space per HeatSystem; splitting needs new buses, loads
      and technology reassignment.
  where:
  - change: Water profile construction
    anchor: scripts/build_hourly_heat_demand.py (use == 'water' branch)
    provenance: scripts/build_hourly_heat_demand.py:intraday_year_profile
  - change: Annual level and efficiency
    anchor: scripts/build_energy_totals.py:idees_per_country ('Water heating') + build_heating_efficiencies;
      scaling in prepare_sector_network.py:build_heat_demand
    provenance: scripts/build_energy_totals.py:Water heating; scripts/build_energy_totals.py:build_heating_efficiencies;
      scripts/prepare_sector_network.py:build_heat_demand
  - change: Merging into HeatSystem loads
    anchor: scripts/prepare_sector_network.py:add_heat
    provenance: scripts/prepare_sector_network.py:add_heat
  data_dependencies:
  - input: JRC-IDEES RES_hh_fec ('Water heating') / Eurostat FC_OTH_HH_E_WH
    required_for: Annual hot-water totals
    availability: exists by default (retrieved), Europe only
  - input: data/heat_load_profile_BDEW.csv (water columns)
    required_for: Intraday shape
    availability: exists by default
  demand_dimensions:
    driver: JRC-IDEES 'Water heating' final energy per country x water-heating efficiency
    spatial: Population-weighted to clustered regions; HeatSystem split by urban/district-heat
      fractions
    temporal: BDEW intraday weekday/weekend profile only — no degree-day dependence
    scenario: Follows energy_totals_year; no per-year water-specific scaling out of
      the box
---

## pypsa-eur

### Approach

Residential hot water is a distinct column of the heat demand ('residential water') built in build_hourly_heat_demand: for use == 'water' the demand is the BDEW intraday profile only (no degree-day factor). In prepare_sector_network's build_heat_demand it is normalised and scaled to the population-weighted annual total 'total residential water' (JRC-IDEES 'Water heating' row of RES_hh_fec, Eurostat FC_OTH_HH_E_WH for filling) times the country water-heating efficiency; electric water heating is subtracted from the base electricity load. add_heat sums water and space into one load per HeatSystem bus, supplied by the shared heating technologies.

### Mechanism

rule build_hourly_heat_demand (water = intraday profile) -> prepare_sector_network: build_heat_demand (scale to 'total residential water' x efficiency, subtract electric share from elec load) -> add_heat (summed into the HeatSystem heat loads).

### Not covered

No separate hot-water bus/carrier; flat weekly profile with no seasonality or occupancy modelling; water heating is untouched by reduce_space_heat_exogenously, endogenous retrofit and residential heat DSM (all space-only).
