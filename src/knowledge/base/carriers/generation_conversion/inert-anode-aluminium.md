---
id: inert-anode-aluminium
title: Inert-anode aluminium
summary: 'Aluminium smelting with inert (non-carbon) anodes, eliminating the process
  CO2 from consumable carbon anodes in Hall-Heroult electrolysis.

  '
when_to_use:
- inert anode aluminium
- carbon-free aluminium smelting
- green aluminium
- aluminium process emissions
- decarbonise aluminium
- primary vs secondary aluminium
- aluminium smelter electricity
- Al_primary_fraction
- non-ferrous metals demand
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_industry_sector_ratios.py:non_ferrous_metals; scripts/build_industry_sector_ratios.py:Aluminium
      electrolysis (smelting); scripts/build_industrial_production_per_country_tomorrow.py:Al_primary_fraction;
      scripts/prepare_sector_network.py:process emissions CC
  levers:
  - key: industry.Al_primary_fraction
    effect: Per-horizon fraction of aluminium from the primary (smelting) route —
      the only lever acting on anode-related process emissions (by shrinking the primary
      route).
    default: '{2020: 0.4, 2025: 0.375, 2030: 0.35, 2035: 0.325, 2040: 0.3, 2045: 0.25,
      2050: 0.2}'
    provenance: config/config.default.yaml:Al_primary_fraction; scripts/build_industrial_production_per_country_tomorrow.py:Al_primary_fraction
  - key: industry.sector_ratios_fraction_future
    effect: Blend of today's vs future aluminium intensities (energy and process emissions
      alike).
    default: '{2020: 0.0, ..., 2050: 1.0}'
    provenance: config/config.default.yaml:sector_ratios_fraction_future; scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future
  - key: sector.co2_sequestration_potential
    effect: Cap on stored CO2 — bounds how much captured aluminium process CO2 the
      'process emissions CC' route can absorb.
    default: '{2030: 40, ..., 2050: 250} (MtCO2/a; 0 before 2030)'
    provenance: config/config.default.yaml:co2_sequestration_potential; scripts/solve_network.py:add_co2_sequestration_limit
  boundary:
  - variant: shrink anode emissions by shifting to secondary aluminium
    rung: L1
    note: lower industry.Al_primary_fraction — the only config-level handle
  - variant: capture aluminium process emissions
    rung: L0
    note: 'endogenous by default via the ''process emissions CC'' link (note: process
      emissions are pooled across industries per node — no aluminium-specific capture
      decision)'
  - variant: 'inert anodes: zero the process-emission intensity of primary aluminium'
    rung: L2
    note: no config key — edit the 'process emission' assignment in the 'Aluminium
      - primary production' block of non_ferrous_metals (build_industry_sector_ratios.py);
      today's country values entering via the intermediate blend need handling too
      (set sector_ratios_fraction_future to 1 for a clean cut, or post-process the
      ratios CSV, L3)
  - variant: inert anodes with changed electricity intensity and phase-in year
    rung: L2
    note: 'same anchor: adjust elec rows alongside the emission row, keyed on the
      planning horizon via the params already passed to the script'
  - variant: endogenous carbon-anode vs inert-anode competition
    rung: L5
    note: needs aluminium as a material bus with competing smelter Links and an inert-anode
      cost row — no material-flow structure exists
  - variant: smelter demand response / modulation
    rung: L5
    note: aluminium electricity is inside the flat 'industry electricity' Load; flexibility
      needs a bespoke demand model
  - variant: site aluminium at real smelter locations
    rung: L2
    note: distribution uses hotmaps 'Non-ferrous metals' emission weights, not an
      aluminium plant list; adding one means a new database branch in build_industrial_distribution_key
      (plus the data, L3)
  where:
  - change: primary/secondary/alumina intensities and the anode process-emission row
    anchor: scripts/build_industry_sector_ratios.py::non_ferrous_metals
    provenance: scripts/build_industry_sector_ratios.py:non_ferrous_metals
  - change: primary/secondary route split
    anchor: scripts/build_industrial_production_per_country_tomorrow.py (Al_primary_fraction
      block)
    provenance: scripts/build_industrial_production_per_country_tomorrow.py:Al_primary_fraction
  - change: process emission venting/capture
    anchor: scripts/prepare_sector_network.py::add_industry ('process emissions' links)
    provenance: scripts/prepare_sector_network.py:process emissions CC
  - change: aluminium spatial distribution
    anchor: scripts/build_industrial_distribution_key.py::build_nodal_distribution_key
      (hotmaps sectors incl. Non-ferrous metals)
    provenance: scripts/build_industrial_distribution_key.py:build_nodal_distribution_key
  data_dependencies:
  - input: JRC-IDEES Non Ferrous Metals sheets (fec/ued/emi, incl. Aluminium electrolysis
      rows)
    required_for: aluminium intensities and process emissions
    availability: retrieved by the workflow (rule retrieve_jrc_idees)
  - input: hotmaps industrial sites database (Non-ferrous metals subsector)
    required_for: nodal distribution of aluminium demand
    availability: retrieved by the workflow (rule retrieve_hotmaps_industrial_sites)
  - input: inert-anode technology cost/intensity data
    required_for: any explicit inert-anode representation
    availability: absent — would have to be sourced
---

## pypsa-eur

### Approach

Aluminium is a well-resolved exogenous demand sector, but no inert-anode option exists. build_industry_sector_ratios:: non_ferrous_metals builds three sectors from JRC-IDEES: "Alumina production" (high-enthalpy heat to methane, refining electrified), "Aluminium - primary production" (explicit "Aluminium electrolysis (smelting)" electricity plus electrified processing/finishing, and a process-emission intensity in tCO2/t from the IDEES emissions sheet — this row is where carbon-anode CO2 lives) and the fully electric "Aluminium - secondary production". The route lever is industry.Al_primary_fraction (default 0.4 in 2020 -> 0.2 in 2050): build_industrial_production_per_country_tomorrow shifts production from primary to secondary, which zeroes anode emissions per shifted tonne as a side effect. Primary-route process emissions join the nodal "process emissions" Load in add_industry, where they are vented or captured by the unconditional "process emissions CC" link. Aluminium and alumina heat are flat exogenous fuel loads like every other sector's (no temperature bands, no fuel choice).

### Mechanism

rule build_industry_sector_ratios (non_ferrous_metals) -> rule build_industrial_production_per_country_tomorrow (Al_primary_fraction split) -> rule build_industrial_distribution_key (hotmaps "Non-ferrous metals" emission-weighted keys; no dedicated aluminium plant database) -> rule build_industrial_energy_demand_per_node -> add_industry ("industry electricity" load, "process emissions" load).

### Not covered

No anode representation of any kind: no inert-anode technology, cost row, or config key; no endogenous choice between carbon and inert anodes; no PFC emissions (only CO2). Inert anodes can only be represented by editing the primary-aluminium process-emission intensity in code (or post-processing the sector-ratios resource) — note the future ratio blends with today's country values via industry.sector_ratios_fraction_future, so both ends may need touching. Smelters have no capacity, flexibility or modulation (aluminium electricity is part of the flat "industry electricity" load — no smelter demand response). Aluminium production tonnage has no growth/decline lever beyond the primary/secondary split.
