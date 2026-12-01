---
levers:
- key: renewable.hydro.carriers
  effect: Which hydro carriers (ror/PHS/hydro) are built into the network.
  default: "['ror', 'PHS', 'hydro']"
  provenance: "config/config.default.yaml:carriers;scripts/add_electricity.py:hydro"
boundary: []
---

## Approach

Reservoir hydro, run-of-river and pumped hydro storage units.

## Mechanism

Inflow comes from the cutout runoff scaled to national hydro statistics.

## Not covered

Cascaded reservoirs.
