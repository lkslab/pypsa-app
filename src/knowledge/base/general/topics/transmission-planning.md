---
id: transmission-planning
title: Transmission planning
question: 'Where and when should transmission be built, what does congestion or non-building
  cost, and which corridors are robust across scenarios? The highest-urgency topic
  globally: FERC 1920 (US), UHV (China), power pools (Africa/ASEAN), REZs (Australia).'
when_to_use:
- where should we build transmission
- grid expansion plan / TYNDP-style study
- cost of not building the grid
- corridor selection under uncertainty
- co-optimize generation and transmission
analysis: null
quantities:
- id: system-cost
user_inputs: []
deliverables:
- id: compare_system_cost
  kind: figure
  title: System cost by carrier
  shows: 'the cost of not building: total cost across cap values or with/without'
  quantities:
  - system-cost
  preset: compare_system_cost
---
