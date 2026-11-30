---
id: liquid-air-storage
title: Liquid-air storage (LAES)
summary: Liquid-air (cryogenic) energy storage — electricity stored by liquefying
  air, siting-free with asymmetric charge/discharge plants.
when_to_use:
- liquid air energy storage / LAES
- cryogenic energy storage
- Highview-style storage
- siting-free long-duration storage without geology
- 'pypsa-eur config token: lair'
- 'known in pypsa-eur as: lair, lair charger, lair discharger'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/add_electricity.py:STORE_LOOKUP; scripts/add_electricity.py:Liquid-Air-store;
      scripts/add_electricity.py:attach_stores; scripts/process_cost_data.py:costs_for_storage;
      scripts/add_electricity.py:SECTOR_CARRIERS
  levers:
  - key: electricity.extendable_carriers.StorageUnit
    effect: Add 'lair' for a fixed-duration (max_hours.lair = 12 h) LAES StorageUnit
      at every bus.
    default: '[] (empty)'
    provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_storageunits
  - key: electricity.extendable_carriers.Store
    effect: Add 'lair' for the Store+Links representation with endogenous duration
      and independently sized liquefier/recovery plants.
    default: '[battery, H2]'
    provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_stores
  - key: electricity.max_hours.lair
    effect: Duration (h) of the LAES StorageUnit and of its synthesised combined cost
      row.
    default: '12'
    provenance: config/config.default.yaml:max_hours; scripts/process_cost_data.py:costs_for_storage
  - key: costs.overwrites
    effect: Override the Liquid-Air rows' investment/efficiency/lifetime (or rows
      in data/custom_costs.csv via costs.custom_cost_fn).
    default: '{} (empty)'
    provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
  boundary:
  - variant: LAES as a 12h StorageUnit at every bus
    rung: L1
    note: add 'lair' to electricity.extendable_carriers.StorageUnit — max_hours and
      cost rows already wired
  - variant: LAES with endogenous duration and asymmetric plants (Store+Links)
    rung: L1
    note: add 'lair' to extendable_carriers.Store — the cleanest wired representation
      among the chemistries (both links costed)
  - variant: change duration, costs or efficiencies
    rung: L1
    note: electricity.max_hours.lair + costs.overwrites / data/custom_costs.csv (charge
      and discharge efficiency live on their own rows)
  - variant: LAES in sector-coupled runs
    rung: L2
    note: add a Bus/Store/charger/discharger block in prepare_sector_network (home
      battery block is the template)
  - variant: cold-store recycling / waste-heat boosted discharge
    rung: L5
    note: efficiency coupling between charge and discharge states has no PyPSA component
      analogue here; bespoke logic
  where:
  - change: carrier activation and component creation
    anchor: scripts/add_electricity.py::attach_storageunits / ::attach_stores + STORE_LOOKUP
      'lair' entry (rule compose_network)
    provenance: scripts/add_electricity.py:attach_stores; scripts/add_electricity.py:STORE_LOOKUP
  - change: combined cost row synthesis
    anchor: scripts/process_cost_data.py::prepare_costs (costs_for_storage loop over
      electricity.max_hours)
    provenance: scripts/process_cost_data.py:costs_for_storage
  - change: sector-run storage additions
    anchor: scripts/prepare_sector_network.py (insert_electricity_distribution_grid
      home battery block as template)
    provenance: scripts/prepare_sector_network.py:insert_electricity_distribution_grid
  data_dependencies:
  - input: cost rows 'Liquid-Air-store', 'Liquid-Air-charger', 'Liquid-Air-discharger'
      in the technology-data costs file
    required_for: both LAES representations
    availability: exists by default via retrieve_costs + rule process_cost_data (verified
      in a locally built processed costs file)
---

## pypsa-eur

### Approach

Wired but dormant — unlike pypsa-earth, pypsa-eur ships a first-class LAES token spelled "lair": STORE_LOOKUP in scripts/add_electricity.py maps it to "Liquid-Air-store" with SEPARATE "Liquid-Air-charger" and "Liquid-Air-discharger" cost rows (liquefier and power-recovery train priced independently — efficiencies 0.99 / 0.55 in the current costs file), and electricity.max_hours ships lair: 12. It is NOT in either default extendable-carriers list, so no LAES appears in a default run: adding "lair" to electricity.extendable_carriers.StorageUnit yields a fixed-12h StorageUnit at every bus (combined capital cost = 12 * store + charger + discharger, synthesised in prepare_costs); adding it to .Store yields Bus + Store + "lair charger"/"lair discharger" Links with all three capacities optimised independently — the natural LAES representation, and because both links carry their own capital cost the free-discharger caveat of the bicharger chemistries does not apply.

### Mechanism

rule compose_network runs scripts/add_electricity.py: attach_storageunits / attach_stores loop over the configured carrier lists filtered through get_available_storage_carriers (intersection with STORE_LOOKUP); the lair entry uses the charger/discharger (not bicharger) branch, so each link is priced from its own row. rule process_cost_data (scripts/process_cost_data.py::prepare_costs, helper costs_for_storage) builds the combined "lair" row from the electricity.max_hours loop.

### Not covered

Not present in any default run (must be switched on, L1). No coupling between charger and discharger sizing (add_battery_constraints only matches battery names) — acceptable here since both links are costed, but nothing enforces a joint plant. No cold-recycle efficiency coupling (discharge efficiency does not depend on recent charging) and no waste-heat integration. Once switched on it also enters sector-coupled runs (add_electricity drops only SECTOR_CARRIERS, H2 among storage).
