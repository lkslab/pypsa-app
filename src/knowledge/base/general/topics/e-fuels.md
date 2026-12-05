---
id: e-fuels
title: E-fuels
question: 'What does it cost to run ships and aircraft on synthetic fuels — e-methanol,
  e-kerosene, hydrogen — how much synthesis capacity, hydrogen and captured CO2 that
  takes and where it should sit, and when importing the finished fuel beats making
  it: the question shipping lines, airlines, ports, fuel traders and the regulators
  setting fuel mandates ask.'
when_to_use:
- e-fuels for shipping and aviation
- methanol or ammonia or hydrogen ships
- e-kerosene / sustainable aviation fuel cost and build-out
- where should fuel synthesis sit, import or make
- fuel mandates (FuelEU, ReFuelEU) and what they cost the energy system
- green fuel demand and the power it needs
analysis: null
quantities:
- id: optimal-capacity
- id: system-cost
user_inputs: []
deliverables:
- id: capacity_mix
  kind: figure
  title: Capacity by carrier
  shows: synthesis, electrolysis and capture capacity per scenario
  quantities:
  - optimal-capacity
  preset: capacity_mix
- id: compare_system_cost
  kind: figure
  title: System cost by carrier
  shows: candidate fuel splits and make-vs-import on system cost
  quantities:
  - system-cost
  preset: compare_system_cost
---
