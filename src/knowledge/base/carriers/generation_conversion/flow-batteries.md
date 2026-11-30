---
id: flow-batteries
title: Flow batteries
summary: Redox flow batteries (e.g. vanadium) — electrochemical storage with independently
  sized power stack and energy tanks.
when_to_use:
- flow battery / redox flow
- vanadium battery / VRFB
- storage with independent power and energy sizing
- medium-duration storage (8-24h) alternatives to Li-ion
- 'pypsa-eur config token: vanadium'
- 'known in pypsa-eur as: vanadium, vanadium charger, vanadium discharger'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/add_electricity.py:STORE_LOOKUP; scripts/add_electricity.py:Vanadium-Redox-Flow-store;
      scripts/add_electricity.py:attach_storageunits; scripts/process_cost_data.py:costs_for_storage;
      scripts/solve_network.py:add_battery_constraints; scripts/add_electricity.py:SECTOR_CARRIERS
  levers:
  - key: electricity.extendable_carriers.StorageUnit
    effect: Add 'vanadium' for a fixed-duration (max_hours.vanadium) flow-battery
      StorageUnit at every bus — the recommended activation.
    default: '[] (empty)'
    provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_storageunits
  - key: electricity.extendable_carriers.Store
    effect: Add 'vanadium' for the Store+Links representation with endogenous energy/power
      ratio (see the free-discharger caveat in not_covered).
    default: '[battery, H2]'
    provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_stores
  - key: electricity.max_hours.vanadium
    effect: Duration (h) of the vanadium StorageUnit and of its synthesised combined
      cost row.
    default: '10'
    provenance: config/config.default.yaml:max_hours; scripts/process_cost_data.py:costs_for_storage
  - key: costs.overwrites
    effect: Override the Vanadium-Redox-Flow-store/-bicharger rows' investment/efficiency/lifetime
      (or rows in data/custom_costs.csv via costs.custom_cost_fn).
    default: '{} (empty)'
    provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
  boundary:
  - variant: vanadium flow battery as fixed-duration StorageUnit at every bus
    rung: L1
    note: 'add ''vanadium'' to electricity.extendable_carriers.StorageUnit (max_hours.vanadium:
      10 already set)'
  - variant: flow battery with endogenous energy/power ratio
    rung: L1
    note: add 'vanadium' to extendable_carriers.Store — economically sound only after
      fixing the uncoupled free discharger (next variant)
  - variant: couple vanadium charger and discharger sizing (fix the free discharger)
    rung: L2
    note: generalise the name filter in add_battery_constraints (currently 'battery
      charger'/'battery discharger') to also match the other bicharger chemistries,
      or add a parallel constraint
  - variant: different duration or costs
    rung: L1
    note: electricity.max_hours.vanadium + costs.overwrites / data/custom_costs.csv
  - variant: other flow chemistries (Zn-Br etc.) as separate carriers
    rung: L2
    note: add a STORE_LOOKUP entry + electricity.max_hours key; needs matching cost
      rows — none beyond vanadium ship for flow chemistries (Ni-Zn rows exist but
      that is not a flow battery), so likely +L3 rows in data/custom_costs.csv
  - variant: flow battery in sector-coupled runs
    rung: L2
    note: add a Bus/Store/charger/discharger block in prepare_sector_network (the
      'home battery' block in insert_electricity_distribution_grid is the closest
      template); elec-workflow chemistry storage does not survive into sector networks
  - variant: electrolyte degradation / cycle behaviour
    rung: L5
    note: no hook; custom constraint or component logic at solve time
  where:
  - change: carrier activation and component creation
    anchor: scripts/add_electricity.py::attach_storageunits / ::attach_stores + STORE_LOOKUP
      'vanadium' entry (rule compose_network)
    provenance: scripts/add_electricity.py:attach_stores; scripts/add_electricity.py:STORE_LOOKUP
  - change: combined cost row synthesis
    anchor: scripts/process_cost_data.py::prepare_costs (costs_for_storage loop over
      electricity.max_hours)
    provenance: scripts/process_cost_data.py:costs_for_storage
  - change: charger/discharger coupling constraint
    anchor: scripts/solve_network.py::add_battery_constraints (name filter to generalise)
    provenance: scripts/solve_network.py:add_battery_constraints
  - change: sector-run storage additions
    anchor: scripts/prepare_sector_network.py (no chemistry-storage block exists;
      insert_electricity_distribution_grid home battery block as template)
    provenance: scripts/prepare_sector_network.py:insert_electricity_distribution_grid
  data_dependencies:
  - input: cost rows 'Vanadium-Redox-Flow-store' and 'Vanadium-Redox-Flow-bicharger'
      in the technology-data costs file
    required_for: both vanadium representations
    availability: exists by default via retrieve_costs + rule process_cost_data (verified
      in a locally built processed costs file)
---

## pypsa-eur

### Approach

Wired but dormant — unlike pypsa-earth, pypsa-eur has a first-class "vanadium" storage token: STORE_LOOKUP in scripts/add_electricity.py maps it to the "Vanadium-Redox-Flow-store" and "Vanadium-Redox-Flow-bicharger" cost rows, and electricity.max_hours ships vanadium: 10. It is NOT in either default extendable-carriers list, so no flow battery appears in a default run; adding "vanadium" to electricity.extendable_carriers.StorageUnit yields a fixed-10h StorageUnit at every bus (combined capital cost synthesised in prepare_costs as 10 * store + bicharger), and adding it to .Store yields a Bus + Store + "vanadium charger"/"vanadium discharger" Links with independently optimised energy and power — the natural flow-battery representation.

### Mechanism

rule compose_network runs scripts/add_electricity.py: attach_storageunits / attach_stores loop over the configured carrier lists filtered through get_available_storage_carriers (intersection with STORE_LOOKUP); rule process_cost_data (scripts/process_cost_data.py::prepare_costs, helper costs_for_storage) builds the combined "vanadium" cost row from the loop over electricity.max_hours.

### Not covered

Caveat on the Store representation: for bicharger technologies attach_stores charges the full bicharger cost on the charger link and sets discharge_capital_cost = 0.0, and add_battery_constraints in solve_network.py only couples links whose names contain "battery charger"/"battery discharger" — so a "vanadium discharger" link is free AND unconstrained (its p_nom can grow without cost). Prefer the StorageUnit representation, or add a coupling constraint (L2). Sector-coupled runs keep it when listed in extendable_carriers (add_electricity drops only SECTOR_CARRIERS, H2 among storage). No electrolyte degradation, self-discharge, or stack/tank cost split beyond the two cost rows.
