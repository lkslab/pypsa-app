---
id: capacity-expansion
title: Capacity expansion
question: 'What generation, storage, and grid mix meets demand at least cost under
  policy constraints — the canonical IRP/master-plan question every planner, regulator,
  and development bank asks, for any country and target year.

  '
when_to_use:
- least-cost generation mix for [country] by/in [year]
- integrated resource plan / power development plan
- how much solar/wind/storage/gas should we build
- system cost under emissions target
- greenfield vs brownfield expansion study
analysis: null
quantities:
- id: optimal-capacity
- id: system-cost
user_inputs: []
deliverables:
- id: capacity_mix
  kind: figure
  title: Capacity by carrier
  shows: 'what the system built: capacity by carrier, one bar per network'
  quantities:
  - optimal-capacity
  preset: capacity_mix
- id: compare_system_cost
  kind: figure
  title: System cost by carrier
  shows: 'what each scenario costs: system cost by carrier, one bar per network'
  quantities:
  - system-cost
  preset: compare_system_cost
---
