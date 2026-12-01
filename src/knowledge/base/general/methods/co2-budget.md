---
id: co2-budget
title: co2-budget — the CO2 cap every pypsa-eur run carries
family: policy-and-constraints
when_to_use:
- the user names an emissions target (net zero by year, X% below 1990, a carbon budget)
- the user asks what the default run already caps, or wants an uncapped run
- the user says "clean share" or "renewable share" and it has to become a CO2 reduction
- system cost under an emissions target
- the CO2 shadow price (the dual of CO2Limit-upper, n.global_constraints.mu) as a
  result
---
