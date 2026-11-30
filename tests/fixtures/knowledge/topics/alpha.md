---
id: alpha
title: Onshore wind expansion
question: How much onshore wind does the model build and where?
when_to_use:
- how much onshore wind does the model build
- why a region builds no onshore wind
models:
- model: pypsa-eur
  methods:
  - id: flat
    role: compare optimal capacity between two solved networks
  defaults:
  - aspect: carrier
    is: onwind
    note: the statistic is optimal_capacity
  plots:
  - id: capacity_mix
    role: the onshore wind build next to the other carriers
  - id: not_a_preset
    role: a plot id with no preset
  version_anchor: {ref: "308c7397", date: "2026-09-01"}
  unknown_extra_field: ignored
- model: pypsa-earth
---

## pypsa-eur

### Approach

The electricity workflow builds onshore wind as extendable generators per cluster, capped by land eligibility.

### Trade-offs

- coarser clustering hides siting differences inside a region

### Limitations

- land eligibility is computed once per cutout, not per scenario

## pypsa-earth

### Approach

Onshore wind is built from the renewable profile of each region.

### Trade-offs

- profiles are cutout-wide

### Limitations

- no offshore split
