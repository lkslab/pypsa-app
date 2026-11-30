---
id: thermal-storage
title: Thermal storage (water tanks / pit storage)
summary: Storage of heat in hot-water tanks and large water pits (PTES) buffering
  building-level and district heat.
when_to_use:
- thermal energy storage / TES
- hot water tanks / heat storage
- district heating storage
- pit thermal energy storage / PTES
- seasonal heat storage
- heat buffer for heat pumps
- Carnot battery / pumped thermal electricity storage
- molten salt storage
- 'pypsa-eur carrier names: urban central water tanks, residential rural water tanks,
  services rural water tanks, residential urban decentral water tanks, services urban
  decentral water tanks, urban central water pits, water tanks charger, water tanks
  discharger, water pits charger, water pits discharger'
- CSP with storage / molten salt tanks
- store solar thermal heat
- 'known in pypsa-eur as: water tanks, residential rural water tanks, services rural
  water tanks, residential urban decentral water tanks, services urban decentral water
  tanks, urban central water tanks, hot water storage, hot water charging, hot water
  discharging, urban central water tanks charger, urban central water tanks discharger,
  residential rural water tanks charger, residential rural water tanks discharger,
  residential urban decentral water tanks charger, residential urban decentral water
  tanks discharger, services rural water tanks charger, services rural water tanks
  discharger, services urban decentral water tanks charger, services urban decentral
  water tanks discharger, water pits, water pits charger, water pits discharger, urban
  central water pits, urban central water pits charger, urban central water pits discharger,
  aquifer thermal energy storage, aquifer thermal energy storage charger, aquifer
  thermal energy storage discharger'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:add_heat; scripts/solve_network.py:add_TES_energy_to_power_ratio_constraints;
      scripts/solve_network.py:add_TES_charger_ratio_constraints; rules/build_sector.smk:build_ptes_operations;
      scripts/add_brownfield.py:update_dynamic_ptes_capacity; scripts/prepare_sector_network.py:water
      pits charger
  levers:
  - key: sector.ttes
    effect: Adds water tanks at all heat systems (the deprecated sector.tes still
      sets both ttes and ptes.enable, with a warning).
    default: 'true'
    provenance: config/config.default.yaml:ttes; scripts/prepare_sector_network.py:add_heat
  - key: sector.district_heating.ptes.enable
    effect: Adds water pits at urban central nodes, independent of sector.ttes.
    default: 'true'
    provenance: config/config.default.yaml:ptes; scripts/prepare_sector_network.py:enable_ptes
  - key: sector.heating
    effect: Gates add_heat entirely — false removes all heat buses and with them every
      TES.
    default: 'true'
    provenance: config/config.default.yaml:heating; scripts/prepare_sector_network.py:add_heat
  - key: sector.district_heating.ptes.dynamic_capacity
    effect: true applies temperature-dependent e_max_pu profiles (rule build_ptes_operations)
      to the urban central water pits store.
    default: 'false'
    provenance: config/config.default.yaml:dynamic_capacity; scripts/prepare_sector_network.py:ptes_e_max_pu_file
  - key: sector.district_heating.ptes.supplemental_heating.enable
    effect: true derates the water-pit discharger efficiency with the direct-utilisation
      profile (storage temperature vs forward temperature).
    default: 'false'
    provenance: config/config.default.yaml:supplemental_heating; scripts/prepare_sector_network.py:ptes_direct_utilisation_profile
  - key: sector.district_heating.ptes.supplemental_heating.booster_heat_pump
    effect: 'With supplemental_heating.enable and ''ptes'' listed under sector.heat_pump_sources.''urban
      central'': adds a booster heat pump drawing from the water pits (bus2) to lift
      discharge to forward temperature; raises a ValueError if set without enable.'
    default: 'false'
    provenance: config/config.default.yaml:booster_heat_pump; scripts/prepare_sector_network.py:add_heat
  - key: sector.district_heating.ptes.max_top_temperature
    effect: Maximum PTES top temperature used by build_ptes_operations for the e_max_pu
      / direct-utilisation profiles.
    default: '90'
    provenance: config/config.default.yaml:max_top_temperature; scripts/build_ptes_operations/run.py:max_ptes_top_temperature
  - key: sector.district_heating.ptes.min_bottom_temperature
    effect: Minimum PTES bottom temperature for the same profiles.
    default: '35'
    provenance: config/config.default.yaml:min_bottom_temperature; scripts/build_ptes_operations/run.py:min_ptes_bottom_temperature
  - key: sector.district_heating.temperature_limited_stores
    effect: Which stores count as temperature-limited heat sources for the booster-heat-pump
      machinery (default ['ptes']).
    default: '[ptes]'
    provenance: config/config.default.yaml:temperature_limited_stores; scripts/prepare_sector_network.py:temperature_limited_stores
  - key: sector.district_heating.potential
    effect: District-heating footprint (with .progress per horizon) — urban central
      heat buses, and thus water pits, exist only where the share is nonzero.
    default: '0.6'
    provenance: config/config.default.yaml:district_heating; scripts/prepare_sector_network.py:add_heat
  - key: sector.residential_heat.dsm.enable
    effect: Adds building-thermal-inertia 'heat dsm' Stores (overheat/undercool bands)
      using decentral water-tank standing losses — a TES-like flexibility, not an
      asset.
    default: 'false'
    provenance: config/config.default.yaml:residential_heat; scripts/prepare_sector_network.py:heat
      dsm
  - key: costs.overwrites
    effect: Override tank/pit cost rows; note 'energy to power ratio' and 'standing_losses'
      are technology-data columns — changing those needs rows in data/custom_costs.csv
      (costs.custom_cost_fn).
    default: '{} (empty)'
    provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
  boundary:
  - variant: water-tank heat storage at all heat nodes
    rung: L0
    note: default via sector.ttes
  - variant: pit storage (PTES) for district heating
    rung: L0
    note: default at urban central nodes via sector.district_heating.ptes.enable (needs
      a nonzero district heating share, see district-heating carrier card)
  - variant: temperature-dependent PTES capacity and discharge
    rung: L1
    note: 'ptes.dynamic_capacity: true and/or ptes.supplemental_heating.enable: true
      (+ booster_heat_pump with ''ptes'' added to sector.heat_pump_sources.''urban
      central'')'
  - variant: run without thermal storage
    rung: L0
    note: 'sector.ttes: false and sector.district_heating.ptes.enable: false (ATES
      is off by default)'
  - variant: change storage losses or the fixed energy-to-power ratio
    rung: L3
    note: standing_losses and 'energy to power ratio' live in the costs file — author
      rows in data/custom_costs.csv; there is no config time-constant (no tes_tau
      in pypsa-eur)
  - variant: free (endogenous) TES duration
    rung: L2
    note: comment out / gate add_TES_energy_to_power_ratio_constraints in solve_network.py
      extra_functionality — store and charger investments are already independent
      variables
  - variant: Carnot battery / pumped-thermal electricity storage
    rung: L2
    note: cost rows Pumped-Heat-store/charger/discharger exist unconsumed; add an
      elec->heat-store->elec chain (the STORE_LOOKUP pattern in add_electricity.py
      or a new block in prepare_sector_network) — no data gap
  - variant: molten salt / sand / concrete high-temperature storage
    rung: L2
    note: LowT/HighT-Molten-Salt, Sand and Concrete store/charger/discharger rows
      exist unconsumed; needs a code branch and a bus to serve (the industry_heat
      band buses exist behind sector.industry_heat.enable and are the natural bus
      to serve)
  - variant: industrial process-heat storage
    rung: L2
    note: with sector.industry_heat.enable the band buses exist but carry no Store;
      a store/charger/discharger on a band bus is a code branch in add_industry_heat
      using the unconsumed molten-salt / sand / concrete cost rows
  - variant: borehole thermal storage (BTES)
    rung: L5
    note: no code, no cost rows, no geodata; nearest template is the ATES chain (aquifer-thermal-storage
      carrier card)
  where:
  - change: tank and pit component creation (cost keys, standing losses, etpr stamping)
    anchor: scripts/prepare_sector_network.py::add_heat (options['ttes'] block + URBAN_CENTRAL
      water pits block)
    provenance: scripts/prepare_sector_network.py:add_heat
  - change: fixed-duration and charger-ratio constraints
    anchor: scripts/solve_network.py::add_TES_energy_to_power_ratio_constraints /
      ::add_TES_charger_ratio_constraints (called unconditionally in ::extra_functionality)
    provenance: scripts/solve_network.py:add_TES_energy_to_power_ratio_constraints;
      scripts/solve_network.py:extra_functionality
  - change: PTES temperature profiles (e_max_pu, direct utilisation, top temperature)
    anchor: rule build_ptes_operations -> scripts/build_ptes_operations/run.py (params
      from sector.district_heating.ptes)
    provenance: rules/build_sector.smk:build_ptes_operations; scripts/build_ptes_operations/run.py:max_ptes_top_temperature
  - change: booster heat pump wiring
    anchor: scripts/prepare_sector_network.py::add_heat (temperature_limited_stores
      branch, bus2 = water pits)
    provenance: scripts/prepare_sector_network.py:temperature_limited_stores
  - change: myopic PTES capacity update
    anchor: scripts/add_brownfield.py::update_dynamic_ptes_capacity
    provenance: scripts/add_brownfield.py:update_dynamic_ptes_capacity
  data_dependencies:
  - input: cost rows 'central water tank storage', 'decentral water tank storage',
      'central water pit storage' (+ matching charger/discharger rows) incl. the 'energy
      to power ratio' and 'standing_losses' columns
    required_for: all tank/pit TES
    availability: exists by default via retrieve_costs + rule process_cost_data
  - input: heat buses per node (rule compose_network heat workflow; urban central
      where district heat share > 0)
    required_for: placement of tanks and pits
    availability: must be built (default sector workflow)
  - input: ptes_e_max_pu_profiles / ptes_direct_utilisation_profiles NetCDFs per planning
      horizon
    required_for: ptes.dynamic_capacity and ptes.supplemental_heating
    availability: must be built (rule build_ptes_operations; inputs from the district-heating
      temperature approximation chain)
  - input: cost rows 'Pumped-Heat-*', 'LowT-Molten-Salt-*', 'HighT-Molten-Salt-*',
      'Sand-*', 'Concrete-*'
    required_for: the L2 Carnot-battery / high-temperature variants
    availability: exists by default in the technology-data costs file (verified in
      a locally built processed costs file); unconsumed by code at this ref
---

## pypsa-eur

### Approach

Sector runs, on by default (sector.ttes: true for tanks, sector.district_heating.ptes.enable: true for pits). add_heat gives EVERY heat system (residential rural, services rural, residential urban decentral, services urban decentral, urban central) a "{heat system} water tanks" Bus + extendable Store + charger/discharger Links, with capital cost, lifetime and standing_loss (%/h, divided by 100) from the "central|decentral water tank storage" cost rows — losses come from cost data, NOT from a tes_tau time constant as in pypsa-earth. Urban central nodes additionally get "urban central water pits" (PTES) from the "central water pit storage/charger/discharger" rows. Duration is NOT free: at solve time add_TES_energy_to_power_ratio_constraints forces Store e_nom = "energy to power ratio" (a technology-data column stamped onto the charger links) * charger p_nom for water tanks AND pits, and add_TES_charger_ratio_constraints ties charger p_nom = discharger p_nom * efficiency — both added whenever tanks, pits or ATES exist. Two optional PTES refinements from rule build_ptes_operations (temperature-dependent operation between ptes.max_top_temperature 90 C and min_bottom_temperature 35 C): district_heating.ptes.dynamic_capacity applies a time-varying e_max_pu to the pit store, and ptes.supplemental_heating derates the discharger efficiency when the forward temperature exceeds the storage temperature, optionally with a booster heat pump (a water-pit-fed heat pump link added when "ptes" is listed as a heat_pump_source and supplemental_heating.booster_heat_pump is true). In myopic runs, add_brownfield::update_dynamic_ptes_capacity re-scales previous-horizon pit capacities as district-heating temperatures change. Residential demand-side "heat dsm" Stores (sector.residential_heat.dsm) reuse the decentral water-tank standing losses.

### Mechanism

rule compose_network runs scripts/prepare_sector_network.py: add_heat loops over the five HeatSystem values wherever heat buses exist (urban central buses only where the district heating share is nonzero) and creates the tank blocks under options["ttes"] plus the water-pit block for HeatSystem.URBAN_CENTRAL (gated on district_heating.ptes.enable). rule build_ptes_operations (scripts/build_ptes_operations/run.py) precomputes ptes_e_max_pu_profiles, ptes_top_temperature_profiles and ptes_direct_utilisation_profiles per planning horizon from the district-heating temperature approximation. rule solve_network wires the two TES constraints in extra_functionality unconditionally (they skip networks without TES).

### Not covered

No power-to-heat-to-power storage (Carnot battery): technology-data ships "Pumped-Heat-store/charger/discharger", "LowT-Molten-Salt" and "HighT-Molten-Salt", "Sand" and "Concrete" store/charger/discharger rows (verified in a locally built processed costs file), but no code consumes any of them — the tank/pit cost keys are hardcoded in add_heat. No borehole (BTES) storage; aquifer storage exists but as its own chain (see aquifer-thermal-storage carrier card). No industrial process-heat storage: industry heat is a flat per-carrier load in add_industry with no heat bus to attach a Store to. No TES in the electricity-only workflow (there is no heat demand there, and no CSP technology exists in pypsa-eur). Water tanks/pits cannot have free duration — the energy-to-power constraints bind whenever stores and chargers are extendable.
