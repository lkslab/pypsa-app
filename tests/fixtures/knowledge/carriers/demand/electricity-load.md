---
id: electricity-load
title: Electricity load
summary: Hourly electricity demand per node and how it is scaled.
when_to_use:
- how electricity demand is built
models:
- model: pypsa-eur
  version_anchor: {ref: "308c7397", date: "2026-09-01"}
  levers:
  - key: load.scaling_factor
    effect: Scales the whole load.
    default: "1.0"
  boundary:
  - variant: scale the load
    rung: L1
  demand_dimensions:
    sectors: [electricity]
---

## pypsa-eur

### Approach

Hourly national load disaggregated to nodes.

### Mechanism

The load is read per country and spread over the nodes by population and GDP.

### Not covered

Sector coupling demand such as heat and transport.
