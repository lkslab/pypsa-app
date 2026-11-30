---
id: hydro
title: Hydro reservoirs and pumped storage
summary: >-
  Hydro capacity and inflow, with its own take for every model.
when_to_use:
- how hydro capacity or inflow is represented
models:
- model: pypsa-eur
  version_anchor: {ref: "308c7397", date: "2026-09-01"}
  levers:
  - key: renewable.hydro.carriers
    effect: Which hydro carriers (ror/PHS/hydro) are built into the network.
    default: "['ror', 'PHS', 'hydro']"
    provenance: "config/config.default.yaml:carriers;scripts/add_electricity.py:hydro"
  boundary: []
---

## pypsa-eur

### Approach

Reservoir hydro, run-of-river and pumped hydro storage units.

### Mechanism

Inflow comes from the cutout runoff scaled to national hydro statistics.

### Not covered

Cascaded reservoirs.
