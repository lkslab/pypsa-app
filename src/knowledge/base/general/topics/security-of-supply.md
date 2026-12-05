---
id: security-of-supply
title: Security of supply
question: 'Does the plan keep the lights on — through a bad weather year, a cold spell
  with no wind, the loss of a fleet, a corridor or an import — what the shortfall
  would cost, how much firm capacity, storage and reserve the system needs to avoid
  it, and how exposed it is to imports: the question system operators, adequacy bodies,
  regulators and energy ministries ask of every plan before they sign it.'
when_to_use:
- resource adequacy / loss of load risk
- a bad weather year, dunkelflaute, cold spell stress test
- what if a corridor / interconnector / nuclear fleet / gas supply is lost
- value of lost load, unserved energy, firm capacity need
- import dependence and security of supply
- reserve margin or operating reserve requirement
analysis: null
quantities:
- id: energy-balance
- id: system-cost
- id: optimal-capacity
user_inputs: []
deliverables:
- id: dispatch_weeks
  kind: figure
  title: Hourly balance
  shows: the worst week — supply, storage and shedding against demand
  quantities:
  - energy-balance
  preset: dispatch_weeks
- id: compare_system_cost
  kind: figure
  title: System cost by carrier
  shows: reference vs stressed scenarios on system cost and unserved energy
  quantities:
  - system-cost
  preset: compare_system_cost
- id: capacity_mix
  kind: figure
  title: Capacity by carrier
  shows: the firm and storage capacity the stressed plan buys beyond the reference
  quantities:
  - optimal-capacity
  preset: capacity_mix
---
