---
id: carbon-management
title: Carbon management
question: How much carbon capture and removal does a net-zero or net-negative target
  need, which of CCS on point sources, direct air capture and BECCS the system buys
  and at what cost per tonne, how much CO2 has to be moved and stored and where, and
  what happens when sequestration capacity is limited — the question CCS developers,
  storage operators, climate ministries and the bodies writing removal targets ask.
when_to_use:
- how much carbon removal does net zero need
- CCS versus direct air capture versus BECCS
- CO2 transport network and storage siting
- limited sequestration capacity, what then
- cost of a tonne removed / negative emissions target
- residual emissions and how to offset them
analysis: null
quantities:
- id: optimal-capacity
- id: system-cost
user_inputs: []
deliverables:
- id: capacity_mix
  kind: figure
  title: Capacity by carrier
  shows: capture and removal capacity by kind (point-source CC, DAC, BECCS) per scenario
  quantities:
  - optimal-capacity
  preset: capacity_mix
- id: compare_system_cost
  kind: figure
  title: System cost by carrier
  shows: storage potentials and caps against each other, the cost of a tonne removed
  quantities:
  - system-cost
  preset: compare_system_cost
---
