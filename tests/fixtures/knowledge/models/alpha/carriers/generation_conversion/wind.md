---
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
---

## Approach

Onshore and offshore (AC and DC) wind generators at every cluster.

## Mechanism

Capacity per cluster is limited by eligible land times the land-use intensity.

## Not covered

Floating offshore wind.
