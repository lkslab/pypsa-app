---
id: wind
title: Onshore and offshore wind generators
summary: >-
  Where wind generators come from, which config keys size them, and how to
  read their capacity factors.
when_to_use:
- how wind capacity is built, limited, or costed in a solved network
models:
- model: pypsa-eur
  version_anchor: {ref: "308c7397", date: "2026-09-01"}
  levers:
  - key: renewable.onwind.capacity_per_sqkm
    effect: >-
      Land-use intensity assumption for onshore wind, MW per km2 of
      eligible land.
    default: "3"
    provenance: >-
      config/config.default.yaml:capacity_per_sqkm;
      scripts/build_renewable_profiles.py:capacity_per_sqkm
  - key: renewable.onwind.potential
    effect: "Switches the potential calculation approach."
    default: "conservative"
    provenance: >-
      config/config.default.yaml:potential;
      scripts/build_renewable_profiles.py:potential
  boundary:
  - variant: raise/lower onshore wind land-use intensity
    rung: L1
    note: Edit renewable.onwind.capacity_per_sqkm.
- model: pypsa-earth
  version_anchor: {ref: "308c7397", date: "2026-09-01"}
  levers:
  - key: renewable.onwind.capacity_per_sqkm
    effect: >-
      Land-use intensity assumption for onshore wind, MW per km2 of
      eligible land.
    default: "3"
    provenance: >-
      config.yaml:capacity_per_sqkm;scripts/build_renewable_profiles.py:capacity_per_sqkm
  boundary:
  - variant: raise/lower onshore wind land-use intensity
    rung: L1
---

## pypsa-eur

### Approach

Onshore and offshore (AC and DC) wind generators at every cluster.

### Mechanism

Capacity per cluster is limited by eligible land times the land-use intensity.

### Not covered

Floating offshore wind.

## pypsa-earth

### Approach

Offshore AC and DC are not split; a single offwind carrier is used.

### Mechanism

Capacity per region follows the renewable profile of the region.

### Not covered

An offshore AC and DC split.
