---
id: demand-temporal-profiles
title: Temporal profiles of demand
summary: What gives each demand its shape in time — degree-day heat profiles, intraday
  standard load profiles, weekly traffic shapes, and the flat annual-average loads
  used for everything else.
when_to_use:
- demand profile shape / load curve over the day or year
- heat demand seasonality / winter peak
- why is industry demand flat
- EV charging / transport demand pattern
- intraday profile / standard load profile / BDEW
- weekday weekend demand difference
- temperature-dependent demand
- make a load time-varying
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: rules/build_sector.smk:rule build_daily_heat_demand ; scripts/build_daily_heat_demand.py:cutout.heat_demand
      ; scripts/build_hourly_heat_demand.py:heat_dsm_profile ; scripts/build_transport_demand.py:transport_degree_factor
      ; scripts/prepare_sector_network.py:def build_heat_demand ; scripts/build_industrial_electricity_profiles.py:build_electricity_profiles
      ; scripts/prepare_sector_network.py:temporal_electricity_industry_load
  levers:
  - key: sector.transport_heating_deadband_lower
    effect: Temperature deadband bound for the vehicle heating correction (with _upper
      and ICE_/EV_ degree factor siblings).
    default: '15.0'
    provenance: config/config.default.yaml:transport_heating_deadband_lower ; scripts/build_transport_demand.py:transport_degree_factor
  - key: sector.bev_dsm_restriction_time
    effect: Hour at which EV batteries must hold bev_dsm_restriction_value state of
      charge — shapes the weekly EV DSM profile.
    default: '7'
    provenance: config/config.default.yaml:bev_dsm_restriction_time ; scripts/build_transport_demand.py:bev_dsm_profile
  - key: sector.residential_heat.dsm
    effect: Enables/parameterises the building-thermal-mass DSM profile (restriction_time
      checkpoint hours) generated alongside hourly heat demand.
    default: '{dsm: {enable: false, restriction_time: [10, 22], restriction_value:
      per-year dict, ...}}'
    provenance: config/config.default.yaml:residential_heat ; scripts/build_hourly_heat_demand.py:heat_dsm_profile
  - key: energy.energy_totals_year
    effect: Base-year annual totals that the hourly heat/transport shapes are scaled
      to.
    default: '2023'
    provenance: config/config.default.yaml:energy_totals_year ; rules/build_sector.smk:energy_totals_year
  - key: industry.temporal_electricity_industry_load
    effect: true gives the 'industry electricity' load an hourly shape (FfE branch
      profiles weighted by the node's sector mix) instead of annual / nhours; false
      restores the flat load and skips building the profile file (compose_network
      only asks for it when true).
    default: 'true'
    provenance: config/config.default.yaml:temporal_electricity_industry_load ; scripts/prepare_sector_network.py:temporal_electricity_industry_load
  boundary:
  - variant: Tune vehicle heating correction or EV DSM window
    rung: L0
    note: sector.transport_heating_deadband_* / bev_* keys.
  - variant: Different intraday heat profiles
    rung: L3
    note: Replace data/heat_load_profile_BDEW.csv (input heat_profile of rule build_hourly_heat_demand).
  - variant: Country-specific traffic shape
    rung: L3
    note: Replace the traffic_data_KFZ/Pkw count inputs of rule build_transport_demand;
      per-country differentiation would additionally need a small code edit (L2).
  - variant: Hourly industry electricity load
    rung: L0
    note: 'industry.temporal_electricity_industry_load: true, the default (method
      [[industry-load-profiles]]); German 2017 FfE branch shapes projected to every
      country. Set false for a flat load.'
  - variant: Time-varying industry fuel and heat loads
    rung: L2
    note: add_industry sets p_set as annual / nhours constants for every non-electricity
      carrier and the sector.industry_heat bands; introducing profiles means editing
      those n.add calls in prepare_sector_network.py.
  - variant: Change the HDD threshold or use hourly heat conversion
    rung: L2
    note: build_daily_heat_demand.py calls cutout.heat_demand with defaults on daily-resampled
      snapshots; parameters/resolution are edited there.
  where:
  - change: Daily HDD heat demand
    anchor: scripts/build_daily_heat_demand.py (rule build_daily_heat_demand)
    provenance: scripts/build_daily_heat_demand.py:cutout.heat_demand
  - change: Intraday shaping + heat DSM profile
    anchor: scripts/build_hourly_heat_demand.py (rule build_hourly_heat_demand, input
      heat_load_profile_BDEW)
    provenance: rules/build_sector.smk:heat_load_profile_BDEW ; scripts/build_hourly_heat_demand.py:intraday_profiles
  - change: Scaling heat shape to annual totals
    anchor: scripts/prepare_sector_network.py function build_heat_demand (used by
      add_heat)
    provenance: scripts/prepare_sector_network.py:def add_heat
  - change: Transport shape, availability and DSM profiles
    anchor: scripts/build_transport_demand.py (rule build_transport_demand)
    provenance: rules/build_sector.smk:rule build_transport_demand ; scripts/build_transport_demand.py:bev_availability_profile
  - change: Flat industry loads
    anchor: scripts/prepare_sector_network.py function add_industry (p_set = ... /
      nhours)
    provenance: scripts/prepare_sector_network.py:def add_industry ; scripts/prepare_sector_network.py:nhours
  - change: Industry electricity profile (branch mapping, calendar shift, holidays)
    anchor: scripts/build_industrial_electricity_profiles.py (INDUSTRY_CATEGORY_TO_PROFILE,
      shift_profiles; rule build_industrial_electricity_profiles)
    provenance: scripts/build_industrial_electricity_profiles.py:INDUSTRY_CATEGORY_TO_PROFILE
      ; scripts/build_industrial_electricity_profiles.py:shift_profiles ; rules/build_sector.smk:build_industrial_electricity_profiles
      ; rules/retrieve.smk:retrieve_ffe_industry_load_profiles
  - change: Weekly-profile tiling helper
    anchor: scripts/_helpers.py function generate_periodic_profiles
    provenance: scripts/_helpers.py:generate_periodic_profiles
  data_dependencies:
  - input: Weather cutout (temperature)
    required_for: Heat degree days and transport temperature correction
    availability: exists by default for Europe (retrieved cutouts)
  - input: data/heat_load_profile_BDEW.csv
    required_for: Intraday heat shape
    availability: exists by default
  - input: Traffic count series (kfz.csv / pkw.csv, mobility_profiles dataset)
    required_for: Transport shape and BEV availability
    availability: exists by default (retrieved dataset; German counts applied Europe-wide)
  - input: FfE open data id 59, Normed Industrial Electrical Load Profile (Germany)
      2017, hourly per NACE branch (CC-BY-4.0, dataset ffe_industry_load_profiles
      in data/versions.csv)
    required_for: the hourly industry electricity profile (on by default)
    availability: retrieved by rule retrieve_ffe_industry_load_profiles; Germany only,
      applied Europe-wide
  - input: Population layouts per cluster
    required_for: Population-weighted heat profiles
    availability: must be built (build_population_layouts rules)
  demand_dimensions:
    driver: Shapes from temperature, BDEW standard load profiles, traffic counts;
      levels from energy totals
    spatial: Profiles per clustered region via population-weighted cutout cells
    temporal: 'Heat: daily HDD x BDEW intraday (+ optional thermal-mass DSM); transport:
      weekly traffic x temperature correction (+ BEV avail/DSM); industry: constant
      (electricity optionally hourly FfE branch profiles)'
    scenario: Shapes scenario-invariant; totals and technology shares change per planning
      horizon
---

## pypsa-eur

### Approach

(1) Heat: rule build_daily_heat_demand converts cutout temperature to population-weighted daily heating-degree-day demand per region (atlite cutout.heat_demand); rule build_hourly_heat_demand multiplies by BDEW intraday weekday/weekend profiles (data/heat_load_profile_BDEW.csv) — space heat = daily HDD x intraday, water heat = intraday only — and also emits a residential-heat DSM availability profile (heat_dsm_profile, checkpoint hours from sector.residential_heat.dsm.restriction_time). The hourly shape is scaled to pop-weighted annual totals in prepare_sector_network (build_heat_demand function). (2) Land transport: rule build_transport_demand tiles the German weekly traffic count over the year (generate_periodic_profiles from scripts/_helpers.py), corrects for vehicle heating/cooling via transport_degree_factor, and produces BEV availability (bev_availability_profile) and DSM (bev_dsm_profile) series consumed by add_land_transport. (3) Industry and most fuel demands are constant: annual totals divided by nhours in add_industry (p_set = .../ nhours), including the temperature-banded process heat loads of sector.industry_heat (annual / 8760 there, the same on full-year runs). The one exception is the "industry electricity" load: with industry.temporal_electricity_industry_load (ON by default; method industry-load-profiles) add_industry takes its p_set from the hourly profile of rule build_industrial_electricity_profiles (FfE open data id 59, German 2017 normed load profiles per NACE branch, weighted by the node's electricity demand per subsector from the horizon's sector ratios and production, shifted onto the target calendar with the country's own holidays and local time; chemicals and non-ferrous metals borrow the near-flat paper and steel profiles). (4) Baseline electricity keeps its measured hourly shape (see electricity-load).

### Mechanism

generate_periodic_profiles lives in scripts/_helpers.py and applies per-country timezones. Degree-day and BEV parameters are sector config keys (transport_heating_deadband_*, bev_avail_max/mean, bev_dsm_restriction_time/value); daily heat demand resolution is fixed (snapshots resampled to daily) and the atlite threshold is left at its default in build_daily_heat_demand.py.

### Not covered

Industry fuel and heat loads have no profiles (flat by construction), and the default industry electricity profile is German branch shapes projected onto every country, one shape per branch with no plant-level flexibility; the traffic shape is one German weekly profile for all countries; BDEW profiles are German standard load profiles applied Europe-wide; no explicit holiday calendar; space cooling exists only insofar as configured elsewhere, not as part of this heat-profile pipeline.
