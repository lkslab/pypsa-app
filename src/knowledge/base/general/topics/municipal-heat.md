---
id: municipal-heat
title: Municipal heat
question: 'Should a city or region expand district heating or go building by building
  with heat pumps, which heat sources should the network run on — large heat pumps,
  geothermal, waste heat, CHP — how much heat storage does it need, and what does
  each path cost the power system: the question municipal heat plans, city utilities
  and district-heating operators have to answer under heat-planning laws.'
when_to_use:
- district heating versus heat pumps for a city or region
- municipal heat plan / heat zoning / heat planning law
- which heat sources for district heating (geothermal, waste heat, large heat pumps)
- heat storage and seasonal storage for a heat network
- heat pump rollout and its impact on the power grid
- decarbonising building heat
analysis: null
quantities:
- id: optimal-capacity
- id: energy-balance
- id: system-cost
user_inputs: []
deliverables:
- id: capacity_mix
  kind: figure
  title: Capacity by carrier
  shows: district-heat supply capacity by carrier per scenario, and the decentral
    heat pump build
  quantities:
  - optimal-capacity
  preset: capacity_mix
- id: dispatch_weeks
  kind: figure
  title: Hourly balance
  shows: a winter week of the urban central heat balance — sources, storage, venting
  quantities:
  - energy-balance
  preset: dispatch_weeks
- id: compare_system_cost
  kind: figure
  title: System cost by carrier
  shows: expand vs hold the network, with vs without storage, source sets
  quantities:
  - system-cost
  preset: compare_system_cost
---
