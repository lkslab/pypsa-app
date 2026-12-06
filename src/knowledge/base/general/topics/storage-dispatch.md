---
id: storage-dispatch
title: Storage dispatch
question: How much storage does the system need, of what duration and where, how is
  it dispatched against prices and constraints, and what does it earn across arbitrage,
  capacity and ancillary revenues? Sizing for planners, dispatch and the business
  case for developers and investors, from grid batteries to seasonal hydrogen.
when_to_use:
- how much battery storage does [system] need
- optimal battery power vs energy (duration) split
- where to site grid-scale batteries
- battery value / arbitrage revenue at a node
- storage vs grid vs peakers as substitutes
- how much long-duration / seasonal storage do we need
- hydrogen caverns vs pumped hydro vs iron-air for multi-day gaps
- storage duration mix at high VRE shares
- seasonal storage gap under deep decarbonization
- storage vs grid vs flexible demand as substitutes
- business case / revenue stack for a battery
- storage earnings beyond energy arbitrage
- capacity market plus ancillary revenue for storage
- merchant storage investment case
- how storage revenue shifts as VRE share rises
analysis: null
quantities:
- id: energy-balance
- id: electricity-price
- id: optimal-capacity
- id: system-cost
user_inputs: []
deliverables:
- id: dispatch_weeks
  kind: figure
  title: Hourly balance
  shows: 'how the store is dispatched: the hourly balance in the weeks that set its
    value'
  quantities:
  - energy-balance
  preset: dispatch_weeks
- id: price_duration
  kind: figure
  title: Price duration curve
  shows: 'what it earns against: each bus carrier''s price sorted descending over the
    share of snapshots'
  quantities:
  - electricity-price
  preset: price_duration
- id: marginal_prices
  kind: figure
  title: Mean price by bus carrier
  shows: 'the level: load-weighted mean price per bus carrier, one bar per network'
  quantities:
  - electricity-price
  preset: marginal_prices
- id: capacity_mix
  kind: figure
  title: Capacity by carrier
  shows: 'how much and of what: optimal storage power and energy beside generation'
  quantities:
  - optimal-capacity
  preset: capacity_mix
- id: compare_system_cost
  kind: figure
  title: System cost by carrier
  shows: 'what storage saves the system: total cost across variants or with/without'
  quantities:
  - system-cost
  preset: compare_system_cost
---
