---
id: gravity-storage
title: Gravity storage
summary: Gravity-based electricity storage — lifting solid masses (bricks/blocks)
  or water in shafts to store potential energy.
when_to_use:
- gravity storage / gravity battery
- Energy Vault style block towers
- mine-shaft weight storage
- gravitational potential energy storage
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/add_electricity.py:STORE_LOOKUP; scripts/add_electricity.py:get_available_storage_carriers;
      scripts/process_cost_data.py:costs_for_storage; scripts/add_electricity.py:attach_stores
  levers:
  - key: electricity.extendable_carriers.StorageUnit
    effect: Where a new gravity carrier must be listed for the fixed-duration StorageUnit
      representation (config half of the L2 wiring).
    default: '[] (empty)'
    provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_storageunits
  - key: electricity.extendable_carriers.Store
    effect: Where a new gravity carrier must be listed for the Store+Links representation.
    default: '[battery, H2]'
    provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_stores
  - key: electricity.max_hours.pair
    effect: Proxy route — re-cost the wired adiabatic-CAES token 'pair' (same store+bicharger
      structure) with gravity numbers and a suitable duration.
    default: '24'
    provenance: config/config.default.yaml:max_hours; scripts/add_electricity.py:Compressed-Air-Adiabatic-store
  - key: costs.custom_cost_fn
    effect: Custom-costs CSV for overriding the proxy rows (or tuning the Gravity-*
      rows once wired); overwrite_costs also accepts brand-new technology rows.
    default: data/custom_costs.csv
    provenance: config/config.default.yaml:custom_cost_fn; scripts/process_cost_data.py:overwrite_costs
  boundary:
  - variant: gravity storage as a re-costed wired token (proxy)
    rung: L1
    note: activate 'pair' (or 'lfp') in extendable_carriers.StorageUnit, set its max_hours,
      and override its store/bicharger rows with gravity numbers via data/custom_costs.csv
      — loses that token's own technology in the run
  - variant: distinct gravity carrier (brick or water variant)
    rung: L2
    note: add a STORE_LOOKUP entry pointing at 'Gravity-Brick-store'/'Gravity-Brick-bicharger'
      (or a Gravity-Water variant) + an electricity.max_hours key + the carrier in
      extendable_carriers — cost rows exist, no data work
  - variant: couple charger/discharger sizing of the new carrier (Store representation)
    rung: L2
    note: generalise the name filter in add_battery_constraints (bicharger cost sits
      on the charger link only)
  - variant: site-constrained gravity storage (mine shafts, terrain)
    rung: L3
    note: no siting dataset exists; supply regional potentials and cap e_nom_max in
      a Store-representation branch (the salt-cavern e_nom_max pattern in add_h2_gas_infrastructure
      is the in-repo template)
  - variant: discrete block/mass scheduling behaviour
    rung: L5
    note: continuous Store/Link variables cannot represent discrete masses; bespoke
      (integer) formulation
  where:
  - change: new storage carrier wiring (code half)
    anchor: scripts/add_electricity.py STORE_LOOKUP + ::attach_stores / ::attach_storageunits
      (rule compose_network)
    provenance: scripts/add_electricity.py:STORE_LOOKUP; scripts/add_electricity.py:attach_storageunits
  - change: combined cost row synthesis for the new max_hours key
    anchor: scripts/process_cost_data.py::prepare_costs (costs_for_storage loop)
    provenance: scripts/process_cost_data.py:costs_for_storage
  - change: charger/discharger coupling constraint
    anchor: scripts/solve_network.py::add_battery_constraints (name filter to generalise)
    provenance: scripts/solve_network.py:add_battery_constraints
  - change: template for potential-capped stores
    anchor: scripts/prepare_sector_network.py::add_h2_gas_infrastructure (e_nom_max
      from regional potentials)
    provenance: scripts/prepare_sector_network.py:add_h2_gas_infrastructure
  data_dependencies:
  - input: cost rows 'Gravity-Brick-store'/'Gravity-Brick-bicharger', 'Gravity-Water-Aboveground-store'/'-bicharger',
      'Gravity-Water-Underground-store'/'-bicharger'
    required_for: distinct gravity carrier (L2 wiring)
    availability: exists by default in the technology-data costs file (verified in
      a locally built processed costs file); unconsumed by code at this ref
  - input: regional siting/potential data (shafts, terrain)
    required_for: site-constrained gravity storage
    availability: absent — must be provided by the user
---

## pypsa-eur

### Approach

Nothing gravity-storage-specific — grounded absence: no gravity token exists in STORE_LOOKUP (scripts/add_electricity.py) or electricity.max_hours, so no config setting can activate it (the only related concept is pumped hydro, covered by its own carrier card). The gap is purely a wiring gap: the technology-data costs file already ships THREE gravity variants — "Gravity-Brick-store"/"Gravity-Brick-bicharger", "Gravity-Water-Aboveground-store"/"-bicharger" and "Gravity-Water-Underground-store"/"-bicharger" (verified in a locally built processed costs file) — and the generic storage machinery (attach_storageunits / attach_stores) consumes exactly this store+bicharger row shape for the six chemistries it does wire.

### Mechanism

Not built by any rule. The entry points are attach_stores / attach_storageunits in scripts/add_electricity.py (rule add_electricity): both filter the configured carrier lists through get_available_storage_carriers, which intersects with STORE_LOOKUP and silently skips unknown tokens with a warning. rule process_cost_data (scripts/process_cost_data.py::prepare_costs) synthesises a combined capital-cost row for every key of electricity.max_hours via costs_for_storage — a new "gravity" key there requires the matching STORE_LOOKUP entry or prepare_costs raises a KeyError.

### Not covered

Everything gravity-specific: carrier, cost-row consumption, and any siting constraint (shaft/terrain availability — no dataset exists). If wired as a bicharger technology it would inherit the same caveat as lfp/vanadium/pair: the discharger link is free and uncoupled unless add_battery_constraints is generalised. The nearest wired proxy for experiments is "pair" (adiabatic CAES, 24 h, bicharger structure) with overridden costs.
