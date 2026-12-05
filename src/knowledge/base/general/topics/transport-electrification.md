---
id: transport-electrification
title: Transport electrification
question: What does an EV uptake path do to the power system — the charging load by
  region, the capacity and grid it needs, what smart charging and vehicle-to-grid
  are worth, and whether heavy transport should go electric or hydrogen — the question
  transport ministries, fleet operators, charging-network planners and the utilities
  serving them ask.
when_to_use:
- EV uptake and its impact on the power system
- smart charging / vehicle-to-grid value
- electric versus hydrogen trucks and cars
- charging load by region and the capacity it needs
- transport electrification pathway
- fleet electrification and the grid
analysis: null
quantities:
- id: energy-balance
- id: optimal-capacity
- id: system-cost
user_inputs: []
deliverables:
- id: dispatch_weeks
  kind: figure
  title: Hourly balance
  shows: a week of charging, V2G discharge and the EV battery state against the power
    balance
  quantities:
  - energy-balance
  preset: dispatch_weeks
- id: capacity_mix
  kind: figure
  title: Capacity by carrier
  shows: what the system built to serve the charging load, per scenario
  quantities:
  - optimal-capacity
  preset: capacity_mix
- id: compare_system_cost
  kind: figure
  title: System cost by carrier
  shows: uptake paths, smart vs dumb charging, V2G on vs off, electric vs hydrogen
    trucks
  quantities:
  - system-cost
  preset: compare_system_cost
---
