---
id: industrial-decarbonisation
title: Industrial decarbonisation
question: 'How does a region''s industry — steel, chemicals, cement, aluminium, refining
  — get off fossil fuels: which production routes, how much hydrogen and electricity
  they need and where, what process emissions remain and whether to capture them,
  and what the switch costs the energy system — the question industrial clusters,
  ports, sector bodies and the ministries funding the transition ask.'
when_to_use:
- industrial decarbonisation of steel / cement / chemicals / aluminium
- hydrogen direct reduction versus blast furnace
- industrial hydrogen and electricity demand by region
- process emissions and industrial carbon capture
- electrifying industrial process heat
- what does an industrial cluster need from the energy system
analysis: null
quantities:
- id: optimal-capacity
- id: system-cost
user_inputs: []
deliverables:
- id: capacity_mix
  kind: figure
  title: Capacity by carrier
  shows: hydrogen, electricity and capture capacity the industry demand pulls in,
    per scenario
  quantities:
  - optimal-capacity
  preset: capacity_mix
- id: compare_system_cost
  kind: figure
  title: System cost by carrier
  shows: route pathways against each other on system cost and hydrogen need
  quantities:
  - system-cost
  preset: compare_system_cost
---
