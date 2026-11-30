---
id: solar-thermal
title: Solar thermal collectors
summary: 'Solar collectors converting solar irradiation directly to low-temperature
  heat for buildings and district heating networks.

  '
when_to_use:
- solar thermal
- solar water heater
- solar collectors for heating
- solar hot water
- rooftop solar thermal panels
- solar-assisted district heating
- solar district heating plant
- collector tilt / orientation
- 'pypsa-eur carrier names: urban central solar thermal, urban decentral solar thermal,
  rural solar thermal (generators ''... solar thermal collector'')'
- SWH deployment
- 'known in pypsa-eur as: solar thermal, residential rural solar thermal, services
  rural solar thermal, residential urban decentral solar thermal, services urban decentral
  solar thermal, urban central solar thermal'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:add_heat; scripts/prepare_sector_network.py:solar
      thermal collector; scripts/build_solar_thermal_profiles.py:solar_thermal; rules/build_sector.smk:build_solar_thermal_profiles;
      scripts/add_existing_baseyear.py:add_heating_capacities_installed_before_baseyear
  levers:
  - key: sector.solar_thermal
    effect: Master switch; false removes all collector generators (and the profile
      input).
    default: 'true'
    provenance: config/config.default.yaml:solar_thermal; scripts/prepare_sector_network.py:solar_thermal
  - key: sector.solar_cf_correction
    effect: Calibration multiplier on the atlite collector yield.
    default: '0.788457'
    provenance: config/config.default.yaml:solar_cf_correction; scripts/prepare_sector_network.py:solar_cf_correction
  - key: solar_thermal.orientation
    effect: Collector slope/azimuth passed to atlite cutout.solar_thermal.
    default: '{slope: 45.0, azimuth: 180.0}'
    provenance: config/config.default.yaml:orientation; scripts/build_solar_thermal_profiles.py:solar_thermal
  - key: solar_thermal.clearsky_model
    effect: Atlite clearsky model used in the conversion ('simple' or 'enhanced').
    default: simple
    provenance: config/config.default.yaml:clearsky_model; rules/build_sector.smk:build_solar_thermal_profiles
  - key: solar_thermal.cutout
    effect: Which weather cutout drives the collector profile.
    default: default
    provenance: config/config.default.yaml:cutout; rules/build_sector.smk:build_solar_thermal_profiles
  - key: sector.overdimension_heat_generators
    effect: Capital-cost multiplier for peak oversizing (1.1 decentral / 1.0 central
      applies to collectors).
    default: '{decentral: 1.1, central: 1.0}'
    provenance: config/config.default.yaml:overdimension_heat_generators; scripts/prepare_sector_network.py:overdim_factor
  - key: costs.overwrites
    effect: Override 'central solar thermal' / 'decentral solar thermal' investment
      or lifetime.
    default: '{} (empty)'
    provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
  boundary:
  - variant: solar thermal competes for building and district heat
    rung: L0
    note: default — extendable collectors on every heat bus
  - variant: disable solar thermal
    rung: L0
    note: 'sector.solar_thermal: false'
  - variant: change collector tilt/azimuth or clearsky model
    rung: L1
    note: solar_thermal.orientation / solar_thermal.clearsky_model (top-level chapter,
      not under sector:)
  - variant: calibrate collector yield to observed output
    rung: L1
    note: sector.solar_cf_correction
  - variant: rooftop-area or per-capita potential cap
    rung: L2
    note: no key and no potential input; set p_nom_max on the collector n.add in add_heat
      (a data-driven cap would mirror build_solar_rooftop_potentials, L3+L4)
  - variant: only district-scale (or only building-scale) solar thermal
    rung: L2
    note: single global switch covers all five systems; guard the add_heat solar block
      by heat_system to restrict
  - variant: temperature-class collector model (flat-plate vs evacuated tube vs concentrating)
    rung: L5
    note: one atlite parameterisation and one cost row per central/decentral; multiple
      collector classes need parallel profiles + generators
  - variant: solar process heat for industry
    rung: L2
    note: industry heat has no solar route; with sector.industry_heat.enable the band
      buses exist (served by gas/H2/biomass firing, electric boilers and heat pumps
      in add_industry_heat), so a solar-thermal link onto heat100-200 industry is
      a code branch there plus the profile input
  - variant: existing solar thermal stock (brownfield)
    rung: L2
    note: not in the myopic heating vintages; extend add_heating_capacities_installed_before_baseyear
      and the existing_heating_raw.csv data (L3) to include it
  where:
  - change: collector generator creation (profile scaling, costs)
    anchor: scripts/prepare_sector_network.py::add_heat (options['solar_thermal']
      blocks, suffix 'solar thermal collector')
    provenance: scripts/prepare_sector_network.py:solar thermal collector; scripts/prepare_sector_network.py:solar_cf_correction
  - change: yield profile computation
    anchor: scripts/build_solar_thermal_profiles.py (rule build_solar_thermal_profiles;
      atlite cutout.solar_thermal)
    provenance: scripts/build_solar_thermal_profiles.py:cutout.solar_thermal
  - change: collector parameters
    anchor: config solar_thermal chapter (top level), passed as params.solar_thermal
    provenance: config/config.default.yaml:clearsky_model; rules/build_sector.smk:build_solar_thermal_profiles
  data_dependencies:
  - input: atlite cutout named by solar_thermal.cutout + population layout
    required_for: collector yield profile
    availability: exists by default (cutout chain)
  - input: cost rows 'central solar thermal', 'decentral solar thermal'
    required_for: capital cost and lifetime
    availability: exists by default via retrieve_costs + rule process_cost_data
---

## pypsa-eur

### Approach

On by default (sector.solar_thermal: true). Rule build_solar_thermal_profiles computes a population-weighted collector yield time series per cluster region with atlite's cutout.solar_thermal, parameterised by the TOP-LEVEL solar_thermal config chapter (clearsky_model: simple, orientation slope 45 / azimuth 180, own cutout key). In add_heat every heat bus of ALL FIVE heat systems receives an extendable Generator "{heat_system} solar thermal collector" (carrier "{heat_system} solar thermal"): p_max_pu is the profile scaled by sector.solar_cf_correction (0.788457) and divided by 1e3, converting W/m2 into MW per 1000 m2 of collector — capacity is denominated in collector area blocks. Costs come from the technology-data rows "decentral solar thermal" / "central solar thermal" (via heat_system.central_or_decentral) times sector.overdimension_heat_generators. Because it sits on the combined heat bus, it supplies space AND hot water demand, competing against heat pumps, resistive heaters, boilers and CHP, and it pairs naturally with the water tank / water pit stores on the same buses (thermal-storage family) — including seasonal solar-district-heat via urban central water pits.

### Mechanism

rule build_solar_thermal_profiles (input gated on config sector.solar_thermal in rule compose_network) -> solar_thermal_total nc -> prepare_sector_network add_heat (options["solar_thermal"] block reads the profile, applies solar_cf_correction, then adds one collector generator per heat system).

### Not covered

No potential/area cap of any kind: p_nom is unbounded (no p_nom_max, no rooftop-area link — contrast rooftop PV, which gets potentials from rule build_solar_rooftop_potentials; nothing analogous is wired for solar thermal, and solar thermal does not compete with rooftop PV for roof space). No temperature adequacy check against the district heating forward temperature (the same profile feeds 55 C decentral and up-to-130 C urban central buses). No existing solar thermal stock in myopic runs (add_heating_capacities_installed_before_baseyear covers heat pumps, resistive heaters, gas/oil/biomass boilers only; existing_heating_raw.csv has no solar thermal column). No concentrating/evacuated-tube vs flat-plate distinction and no solar process heat for industry.
