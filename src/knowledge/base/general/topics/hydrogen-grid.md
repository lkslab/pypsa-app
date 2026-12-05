---
id: hydrogen-grid
title: Hydrogen grid
question: Where does a hydrogen backbone pay off, which gas pipelines should be repurposed
  and which built new, how much cavern storage does the system need, and when is importing
  hydrogen cheaper than making it — the question gas and hydrogen network operators,
  regulators and hydrogen-valley planners ask for the 2030s and 2040s.
when_to_use:
- hydrogen backbone / hydrogen network plan
- repurpose gas pipelines for hydrogen
- where should electrolysers and hydrogen storage sit
- hydrogen imports versus domestic production
- hydrogen demand and supply by region
- gas network decline and stranded pipelines
analysis: null
quantities:
- id: optimal-capacity
- id: system-cost
user_inputs: []
deliverables:
- id: capacity_mix
  kind: figure
  title: Capacity by carrier
  shows: electrolysis, storage and import capacity per scenario
  quantities:
  - optimal-capacity
  preset: capacity_mix
- id: compare_system_cost
  kind: figure
  title: System cost by carrier
  shows: backbone vs no backbone, repurposed vs new-build, import vs domestic
  quantities:
  - system-cost
  preset: compare_system_cost
---
