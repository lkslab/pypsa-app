---
id: dir
title: Curtailment share by carrier
family: diagnostic
when_to_use:
- how much renewable output is spilled
models:
- model: pypsa-eur
  invalidates: [solve_network]
  budget: {jobs: 0, class: minutes}
---

## pypsa-eur

### What

Divides curtailed energy by available energy per carrier over the full horizon.

### Notes

None.
