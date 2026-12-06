---
id: asset-cost-benefit
title: Asset cost-benefit
question: 'Is a specific asset worth building — what system cost does one interconnector,
  line, plant, or storage project save, who captures the benefit, and how does the
  case hold up across scenarios? The standard regulator/TSO study for EU PCIs, TYNDP
  project assessment, and merchant HVDC, and the same with/without machinery for any
  single intervention — an asset, a production pathway (hydrogen-routed green steel
  put in or taken out), or a demand change.

  '
when_to_use:
- cost-benefit analysis of an interconnector or a specific project
- value of a new cross-border link
- is this one asset (line, plant, storage, electrolyser) worth building
- build vs no-build counterfactual for a corridor or project
- TYNDP / PCI style project assessment (PINT or TOOT)
- who benefits from interconnection on each side
- what does hydrogen-routed green steel (or another new production pathway) do to
  the system vs without it
- effect of a demand change or a new large load vs without it
analysis: null
quantities:
- id: system-cost
- id: optimal-capacity
user_inputs: []
deliverables:
- id: compare_system_cost
  kind: figure
  title: System cost by carrier
  shows: 'what each scenario costs: system cost by carrier, one bar per network'
  quantities:
  - system-cost
  preset: compare_system_cost
- id: capacity_mix
  kind: figure
  title: Capacity by carrier
  shows: 'what the system built: capacity by carrier, one bar per network'
  quantities:
  - optimal-capacity
  preset: capacity_mix
---
