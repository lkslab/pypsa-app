---
id: long-duration-storage
title: Long-duration storage (LDES)
summary: Electricity storage with durations from tens of hours to seasonal, used to
  shift energy across days, weeks, or seasons.
when_to_use:
- long-duration energy storage / LDES
- seasonal storage
- multi-day storage / week-long storage
- 100-hour battery
- inter-seasonal balancing of renewables
- storage duration assumptions
- what covers windless weeks (dunkelflaute)
- 'pypsa-eur config tokens: H2, iron-air, pair, lair, vanadium'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/add_electricity.py:attach_stores; scripts/add_electricity.py:attach_storageunits;
      scripts/add_electricity.py:STORE_LOOKUP; scripts/process_cost_data.py:costs_for_storage;
      scripts/prepare_sector_network.py:add_h2_gas_infrastructure; scripts/add_electricity.py:SECTOR_CARRIERS
  levers:
  - key: electricity.extendable_carriers.Store
    effect: Tokens getting the endogenous-duration Store+Links representation — the
      default LDES-capable setup (battery + H2).
    default: '[battery, H2]'
    provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_stores
  - key: electricity.extendable_carriers.StorageUnit
    effect: Tokens getting fixed-duration StorageUnits; combine with electricity.max_hours
      to prescribe LDES durations exogenously.
    default: '[] (empty)'
    provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_storageunits
  - key: electricity.max_hours.H2
    effect: Duration of the H2 StorageUnit representation and its synthesised cost
      row; 168 h = weekly storage.
    default: '168'
    provenance: config/config.default.yaml:max_hours; scripts/process_cost_data.py:costs_for_storage
  - key: electricity.max_hours.iron-air
    effect: Duration of the wired 100-hour iron-air token (see iron-air-batteries
      carrier card).
    default: '100'
    provenance: config/config.default.yaml:max_hours; scripts/add_electricity.py:iron-air
      battery
  - key: electricity.max_hours.battery
    effect: Duration of the battery StorageUnit — set e.g. 100 to fake a 100-hour
      unit with battery cost structure (prefer the wired iron-air token instead).
    default: '6'
    provenance: config/config.default.yaml:max_hours; scripts/process_cost_data.py:costs_for_storage
  - key: sector.hydrogen_underground_storage
    effect: 'Sector runs: cavern-priced, potential-capped seasonal H2 stores (the
      main sector-side LDES upgrade; on by default).'
    default: 'true'
    provenance: config/config.default.yaml:hydrogen_underground_storage; scripts/prepare_sector_network.py:add_h2_gas_infrastructure
  - key: sector.hydrogen_turbine
    effect: H2 turbine re-electrification link in sector runs — the discharge half
      of seasonal H2 power storage (alongside sector.hydrogen_fuel_cell).
    default: 'true'
    provenance: config/config.default.yaml:hydrogen_turbine; scripts/prepare_sector_network.py:add_h2_gas_infrastructure
  - key: sector.enhanced_geothermal.enable
    effect: With .flexible (default true when enabled) adds geothermal reservoir StorageUnits
      of sector.enhanced_geothermal.max_hours (240 h) — an off-by-default dispatchable-LDES
      analogue.
    default: 'false'
    provenance: config/config.default.yaml:enhanced_geothermal; scripts/prepare_sector_network.py:add_enhanced_geothermal
  - key: sector.district_heating.ates.enable
    effect: Seasonal-scale heat storage in aquifers (annual recovery factor; see aquifer-thermal-storage
      carrier card).
    default: 'false'
    provenance: config/config.default.yaml:ates; scripts/prepare_sector_network.py:enable_ates
  boundary:
  - variant: let the model build storage of any duration endogenously
    rung: L0
    note: default — Store+Links for battery and H2; nothing bounds the energy/power
      ratio
  - variant: weekly H2 storage as a single-variable StorageUnit
    rung: L1
    note: add 'H2' to extendable_carriers.StorageUnit (max_hours.H2 already 168)
  - variant: 100-hour iron-air storage
    rung: L1
    note: add 'iron-air' to extendable_carriers.StorageUnit or .Store — fully wired,
      unlike pypsa-earth where this is a code edit
  - variant: 24h/12h/10h mid-duration technologies (CAES, LAES, flow)
    rung: L1
    note: add 'pair'/'lair'/'vanadium' to the extendable carrier lists (see their
      carrier cards for caveats)
  - variant: seasonal H2 at cavern cost with geological caps (sector run)
    rung: L0
    note: default via sector.hydrogen_underground_storage
  - variant: multi-day chemistry storage inside sector-coupled runs
    rung: L2
    note: list the token in electricity.extendable_carriers (add_electricity keeps
      it in sector runs); costs as in the electricity workflow
  - variant: a new named LDES technology as its own token
    rung: L2
    note: add a STORE_LOOKUP entry + electricity.max_hours key + carrier-list entry;
      +L3 (rows in data/custom_costs.csv) if technology-data lacks the cost rows —
      see sodium-ion-batteries/gravity-storage carrier cards for worked examples
  - variant: minimum-duration or duration-window constraint on storage builds
    rung: L5
    note: no hook; custom constraint in solve_network extra_functionality (e.g. tie
      Store-e_nom to Link-p_nom like add_TES_energy_to_power_ratio_constraints does
      for heat)
  where:
  - change: endogenous-duration machinery and the token menu
    anchor: scripts/add_electricity.py::attach_stores / ::attach_storageunits + STORE_LOOKUP
      (rule compose_network)
    provenance: scripts/add_electricity.py:attach_stores; scripts/add_electricity.py:STORE_LOOKUP
  - change: fixed-duration cost synthesis per token
    anchor: scripts/process_cost_data.py::prepare_costs (costs_for_storage loop over
      electricity.max_hours)
    provenance: scripts/process_cost_data.py:costs_for_storage
  - change: sector-chain seasonal H2 (caverns, tanks, re-electrification)
    anchor: scripts/prepare_sector_network.py::add_h2_gas_infrastructure (rule compose_network)
    provenance: scripts/prepare_sector_network.py:add_h2_gas_infrastructure
  - change: custom duration constraints
    anchor: scripts/solve_network.py::extra_functionality (add_TES_energy_to_power_ratio_constraints
      is the pattern for e_nom-to-p_nom coupling)
    provenance: scripts/solve_network.py:extra_functionality; scripts/solve_network.py:add_TES_energy_to_power_ratio_constraints
  data_dependencies:
  - input: 'cost rows for the wired tokens: ''hydrogen storage underground'', ''electrolysis'',
      ''fuel cell'', ''iron-air battery'' (+charge/discharge), ''Compressed-Air-Adiabatic-*'',
      ''Liquid-Air-*'', ''Vanadium-Redox-Flow-*'', ''battery storage''/''battery inverter'''
    required_for: the whole duration ladder
    availability: exists by default via retrieve_costs + rule process_cost_data (verified
      in a locally built processed costs file)
  - input: salt_cavern_potentials.csv
    required_for: geologically capped seasonal H2 in sector runs
    availability: must be built (rule build_salt_cavern_potentials; automatic in the
      sector workflow)
  - input: EGS potential inputs (rule compose_network egs inputs)
    required_for: flexible enhanced geothermal (240 h reservoir)
    availability: must be built; only when sector.enhanced_geothermal.enable
---

## pypsa-eur

### Approach

No tech labelled "LDES", but the model ships a whole duration ladder. Electricity workflow, on by default: the Store+Links representation (extendable_carriers.Store: [battery, H2]) optimises energy and power independently, so duration is endogenous and unbounded — and the H2 chain (Electrolysis -> Store priced at "hydrogen storage underground" -> Fuel Cell) is the de-facto seasonal option, with cavern-cheap energy capacity at every bus. Exogenous fixed durations come via the StorageUnit representation (off by default, extendable_carriers. StorageUnit: []) whose electricity.max_hours dict doubles as the wired LDES menu: H2: 168 (a week), iron-air: 100, pair: 24 (adiabatic CAES), lair: 12, vanadium: 10, plus battery/li-ion/lfp: 6 — each token maps through STORE_LOOKUP to real technology-data cost rows and activates with one config-list edit (see the per-technology carrier cards). Sector chain: geologically capped salt-cavern H2 stores plus tank fallback (sector.hydrogen_underground_storage, see hydrogen-storage-salt-caverns carrier card), H2 turbine / fuel cell re-electrification, and long-duration HEAT storage — urban central water pits (PTES) and, optionally, ATES with an annual recovery factor (thermal-storage and aquifer-thermal-storage carrier cards). Off-by-default flexible enhanced geothermal adds a 240 h reservoir store (sector.enhanced_geothermal.max_hours).

### Mechanism

rule compose_network runs scripts/add_electricity.py: attach_stores (endogenous duration) and attach_storageunits (fixed max_hours), both filtered through get_available_storage_carriers / STORE_LOOKUP; rule process_cost_data (scripts/process_cost_data.py::prepare_costs, helper costs_for_storage) synthesises one combined capital-cost row per electricity.max_hours key. Sector: rule compose_network runs add_h2_gas_infrastructure (H2 stores + re-electrification) and add_heat (PTES/ATES). Solve-time couplings: add_battery_constraints (battery charger=discharger) and the TES constraints in scripts/solve_network.py.

### Not covered

No minimum-duration or duration-band constraint, and no constraint forcing storage to behave seasonally beyond cyclic state of charge (e_cyclic / cyclic_state_of_charge). StorageUnit durations are fixed parameters, never optimised. None of the chemistry tokens beyond battery and H2 are active by default. In sector-coupled runs add_electricity drops the elec-network H2 (prepare_sector_network adds its own H2 chain) and keeps every other listed token, so multi-day electricity storage in a default sector run is H2-only. For bicharger tokens (vanadium, pair, lfp) the Store representation has a free, uncoupled discharger link (see flow-batteries carrier card). No pan-storage duration reporting or LDES target/mandate machinery.
