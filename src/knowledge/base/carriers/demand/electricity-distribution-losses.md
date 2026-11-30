---
id: electricity-distribution-losses
title: Electricity distribution losses as demand
summary: 'Energy lost in the low-voltage distribution grid between transmission nodes
  and final consumers — how the model represents (or deducts) these losses relative
  to measured electricity demand, which already includes them.

  '
when_to_use:
- model distribution grid losses
- grid losses as extra demand
- technical and non-technical losses
- low voltage network losses
- T&D losses in demand data
- why is electricity demand scaled by 0.97
- add a distribution grid / low voltage level
- change distribution grid efficiency
- losses between transmission and consumers
- distribution grid cost of electrification
- 'known in pypsa-eur as: electricity distribution grid, low voltage'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:insert_electricity_distribution_grid;
      scripts/prepare_sector_network.py:lossy_bidirectional_links; scripts/prepare_sector_network.py:Deducting
      distribution losses from electricity demand; config/config.default.yaml:efficiency_static
  levers:
  - key: sector.electricity_distribution_grid
    effect: Adds the LV layer, relocates loads/DERs, rooftop PV and home batteries;
      prerequisite for distribution losses.
    default: 'true'
    provenance: config/config.default.yaml:electricity_distribution_grid; scripts/prepare_sector_network.py:insert_electricity_distribution_grid
  - key: sector.transmission_efficiency.electricity distribution grid.efficiency_static
    effect: 'Sets both the demand deduction factor and the efficiency of each unidirectional
      LV link after the lossy split.

      '
    default: '0.97'
    provenance: config/config.default.yaml:efficiency_static; scripts/prepare_sector_network.py:lossy_bidirectional_links
  - key: sector.transmission_efficiency.enable
    effect: 'List of carriers that get lossy treatment; removing ''electricity distribution
      grid'' keeps the LV link lossless AND skips the demand deduction.

      '
    default: '[DC, H2 pipeline, H2 pipeline retrofitted, gas pipeline, electricity
      distribution grid]'
    provenance: config/config.default.yaml:transmission_efficiency; scripts/prepare_sector_network.py:lossy_bidirectional_links
  boundary:
  - variant: turn the distribution grid layer off
    rung: L0
    note: 'sector.electricity_distribution_grid: false'
  - variant: change the loss rate
    rung: L0
    note: sector.transmission_efficiency.'electricity distribution grid'.efficiency_static
  - variant: keep the LV layer but make it lossless
    rung: L1
    note: remove 'electricity distribution grid' from sector.transmission_efficiency.enable
      (also disables the demand deduction)
  - variant: losses as pure demand deduction without flow-dependent link losses (earth-style)
    rung: L2
    note: decouple the two uses of efficiency_static — needs a small edit in insert_electricity_distribution_grid
      / the lossy loop, since one key drives both
  - variant: per-country loss rates
    rung: L2
    note: efficiency_static is one scalar per carrier; make it bus-dependent in lossy_bidirectional_links
      or scale loads per country in insert_electricity_distribution_grid
  - variant: explicit loss Load as separate demand carrier
    rung: L5
    note: losses are link conversion losses; a tracking Load is flow-dependent — custom
      component/constraint logic
  - variant: distribution grid cost sensitivity
    rung: L1
    note: adjustments.sector factor on the 'electricity distribution grid' Link capital_cost
      (the shipped config example); there is no dedicated cost-factor key
  where:
  - change: LV layer, demand deduction, load/DER relocation, rooftop PV, home battery
    anchor: scripts/prepare_sector_network.py:insert_electricity_distribution_grid
    provenance: scripts/prepare_sector_network.py:insert_electricity_distribution_grid
  - change: lossy split of the LV link (and other enabled carriers)
    anchor: scripts/prepare_sector_network.py:lossy_bidirectional_links (loop over
      options transmission_efficiency)
    provenance: scripts/prepare_sector_network.py:lossy_bidirectional_links
  data_dependencies:
  - input: cost data rows 'electricity distribution grid' (capital_cost, lifetime)
    required_for: CAPEX of the extendable HV-LV link
    availability: exists by default (technology-data derived costs resource)
  - input: solar rooftop potentials resource
    required_for: rooftop PV attached at LV (bundled into the same function)
    availability: must be built (snakemake input solar_rooftop_potentials)
  - input: country-resolved distribution loss rates
    required_for: per-country loss variant
    availability: absent — must be user-supplied
  demand_dimensions:
    driver: electricity demand time series (measured totals include losses); losses
      re-enter endogenously as 1/0.97 uplift on flows through the LV link
    spatial: one LV bus per AC node; uniform loss rate across countries
    temporal: flow-dependent — losses scale with instantaneous LV delivery, including
      electrified heat/transport at LV
    scenario: static efficiency across years; cost sensitivity via adjustments.sector
      (see cost-factor caveat)
---

## pypsa-eur

### Approach

Two-part explicit mechanism in prepare_sector_network. (1) insert_electricity_distribution_grid (gated by sector.electricity_distribution_grid) adds "low voltage" buses, an extendable bidirectional HV-LV Link (initially efficiency=1), deducts embedded losses from measured demand — loads with carrier "electricity" multiplied by efficiency_static (0.97) when "electricity distribution grid" is in transmission_efficiency.enable — and moves electricity loads, BEV/V2G, heat pumps, resistive heaters, micro-CHP to LV; rooftop PV and home batteries attach at LV. (2) Afterwards lossy_bidirectional_links is applied to every enabled carrier including "electricity distribution grid": the LV link is split into two unidirectional links (p_min_pu=0 plus a "-reversed" twin) each with efficiency 0.97, so distribution losses ARE flow-dependent — every MWh delivered to LV consumes ~1.031 MWh at HV, and the deduction avoids double counting against measured totals.

### Mechanism

scripts/prepare_sector_network.py:insert_electricity_distribution_grid plus scripts/prepare_sector_network.py:lossy_bidirectional_links, driven by sector.transmission_efficiency (enable list + per-carrier efficiency_static); distribution grid CAPEX from cost row "electricity distribution grid".

### Not covered

Single uniform loss rate — no per-country or per-voltage-level differentiation; no explicit loss Load component (losses appear as link conversion losses); no non-technical losses; electricity-only workflow (prepare_network) has no LV layer.
