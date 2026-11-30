---
id: industrial-process-emissions
title: Industrial process emissions
summary: 'CO2 released by chemistry rather than combustion — cement calcination, steel
  reduction, ammonia synthesis, steam cracking — represented as a fixed emission stream
  that can be vented or captured, independent of fuel choice.

  '
when_to_use:
- process emissions from cement or steel
- calcination CO2
- capture industrial process CO2
- cement CCS
- non-combustion industrial emissions
- feedstock emissions from petrochemicals
- industry CO2 that cannot be electrified away
- process emissions carbon capture
- 'known in pypsa-eur as: process emissions, process emissions CC, process emissions
  to stored, process emissions to atmosphere'
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - FORECAST's 60+ product/process resolution (clinker, oxygen & electric steel, primary
    & secondary aluminium, ammonia, adipic acid, chlorine, glass, ceramics, coke,
    sinter) ties process emissions to physical production tonnages (PRODCOM/UN), so
    route shifts change them mechanically.
  - Process-specific technologies are distinguished from cross-cutting ones, with
    abatement options (EEMs) diffusing through explicit stock turnover — process emissions
    fall only as capital turns over.
  - The end-use balance separates energy-related from process-related CO2, matching
    the process/energy split both PyPSA models implement.
  sources:
  - https://www.forecast-model.eu/forecast-en/content/methodology.php
  - https://www.sciencedirect.com/science/article/pii/S2211467X18300890
  - https://irees.de/wp-content/uploads/2020/06/1-031-16_Rehfeldt.pdf
  - https://github.com/fraunhofer-isi/forecast-sites
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_industry_sector_ratios.py:Process emissions; scripts/build_industry_sector_ratios.py:NH3_process_emissions;
      scripts/prepare_sector_network.py:process emissions CC; scripts/prepare_sector_network.py:process
      emission from feedstock; scripts/build_industrial_energy_demand_per_node.py:ENDOGENOUS_SUBSECTORS;
      scripts/prepare_sector_network.py:cement_kiln_parameters
  levers:
  - key: industry.NH3_process_emissions
    effect: MtCO2/a ammonia process emissions parameter in the chemicals ratios.
    default: '24.5'
    provenance: config/config.default.yaml:NH3_process_emissions; scripts/build_industry_sector_ratios.py:NH3_process_emissions
  - key: industry.petrochemical_process_emissions
    effect: MtCO2/a steam-cracker process emissions split out of chemicals combustion
      CO2.
    default: '25.5'
    provenance: config/config.default.yaml:petrochemical_process_emissions; scripts/build_industry_sector_ratios.py:petrochemical_process_emissions
  - key: industry.oil_refining_emissions
    effect: tCO2 per MWh of primary oil booked as refining process emissions on the
      oil supply chain.
    default: '0.013'
    provenance: config/config.default.yaml:oil_refining_emissions; scripts/prepare_sector_network.py:oil_refining_emissions
  - key: sector.co2_spatial
    effect: Nodal process-emission buses (regional capture economics) instead of one
      EU bus.
    default: 'true'
    provenance: config/config.default.yaml:co2_spatial; scripts/prepare_sector_network.py:co2_spatial
  - key: industry.St_primary_fraction
    effect: Steel route shares change steel process emissions (with DRI_fraction;
      recycling routes carry less process CO2).
    default: 0.6 (2020) falling to 0.3 (2050)
    provenance: config/config.default.yaml:St_primary_fraction; scripts/build_industrial_production_per_country_tomorrow.py:St_primary_fraction
  - key: industry.process_emissions_cc
    effect: true adds the 'process emissions CC' link on the process-emission buses;
      false leaves venting as the only outlet (the 'no process-emission capture' scenario).
    default: 'true'
    provenance: config/config.default.yaml:process_emissions_cc; scripts/prepare_sector_network.py:process_emissions_cc
  - key: sector.endogenous_sectors
    effect: Listing steel or cement moves their process emissions from the exogenous
      load to outputs of the route links, vented or captured per node.
    default: '[]'
    provenance: config/config.default.yaml:endogenous_sectors; scripts/build_industrial_energy_demand_per_node.py:ENDOGENOUS_SUBSECTORS
  boundary:
  - variant: let the optimiser capture process emissions
    rung: L0
    note: 'built-in (industry.process_emissions_cc: true): process emissions CC link
      competes with venting given CO2 storage; tune via sector.co2_sequestration_potential.'
  - variant: no capture of industrial process emissions
    rung: L0
    note: 'industry.process_emissions_cc: false (the vent link stays); with the routes
      switch on it also drops the steel and cement CC retrofit links'
  - variant: steel and cement process CO2 as route outputs with vent-or-capture per
      node
    rung: L0
    note: 'sector.endogenous_sectors: [steel, cement] (see [[steel-routes-endogenous]],
      [[cement-routes-endogenous]] and the method [[industry-routes-endogenous]])'
  - variant: cut process emissions via route shift (more EAF/recycling)
    rung: L1
    note: St_primary_fraction / DRI_fraction / HVC_*_fraction per-year dicts.
  - variant: change a sector's process-emission intensity
    rung: L2
    note: edit the s_emi handling in the sector function of build_industry_sector_ratios.
  - variant: add a process-emission-free route (e.g. novel cement)
    rung: L5
    note: needs a new production route with its own ratios column and share logic
      — no slot exists.
  - variant: region-specific emission factors from national inventories
    rung: L3
    note: ratios are EU-average from JRC-IDEES; per-country factors mean editing/adding
      the country dimension in the ratios inputs.
  where:
  - change: per-sector process-emission ratios
    anchor: sector functions in build_industry_sector_ratios (iron_and_steel, chemicals_industry,
      nonmetalic_mineral_products)
    provenance: scripts/build_industry_sector_ratios.py:iron_and_steel; scripts/build_industry_sector_ratios.py:nonmetalic_mineral_products
  - change: process-emission buses, venting, CC
    anchor: add_industry in prepare_sector_network (spatial.co2.process_emissions)
    provenance: scripts/prepare_sector_network.py:add_industry; scripts/prepare_sector_network.py:process_emissions
  - change: feedstock-emission booking on naphtha
    anchor: process_co2_per_naphtha in add_industry
    provenance: scripts/prepare_sector_network.py:process_co2_per_naphtha
  - change: route shares driving the totals
    anchor: rule build_industrial_production_per_country_tomorrow
    provenance: rules/build_sector.smk:rule build_industrial_production_per_country_tomorrow
  data_dependencies:
  - input: JRC-IDEES emission sheets (s_emi Process emissions rows)
    required_for: per-sector tCO2/t ratios
    availability: must be built (retrieved); EU-focused
  - input: CO2 transport/storage representation (co2_spatial, co2_network, sequestration
      potentials)
    required_for: capture vs venting competition
    availability: exists by default
  - input: cement capture cost rows in technology-data
    required_for: process emissions CC link
    availability: exists by default
  demand_dimensions:
    driver: kt/a production per route x tCO2/t process-emission ratios (JRC-IDEES
      + NH3/petrochemical parameters)
    spatial: nodal process-emission buses at industrial sites (co2_spatial) — capture
      siting is economically meaningful
    temporal: flat annual/nhours negative loads; capture dispatch optimised hourly
    scenario: route-share dicts and sector_ratios_fraction_future per planning horizon
---

## pypsa-eur

### Approach

Covered per production route. build_industry_sector_ratios derives "process emission" and "process emission from feedstock" rows (tCO2/t) per sector from JRC-IDEES "Process emissions" data, with ammonia (NH3_process_emissions) and steam-cracker (petrochemical_process_ emissions) parameters; route shares (Integrated steelworks vs Electric arc vs DRI, HVC primary vs recycling, cement) automatically change the totals. prepare_sector_network.add_industry attaches nodal (co2_spatial) process-emission buses with negative loads, a venting link and a "process emissions CC" link at cement-capture cost; feedstock emissions ride on the naphtha supply link (efficiency2) into the same buses; oil refining adds oil_refining_emissions per unit of primary oil. A node's process emission is not clipped at zero, although JRC-IDEES gives HVC a negative process emission in later horizons. With steel or cement in sector.endogenous_sectors (empty by default; see steel-routes-endogenous, cement-routes-endogenous) their process emissions leave this load and become link outputs: the BOF and gas-DRI CO2 lands on per-node "steel emission" buses, the kiln's process emission (the country's Cement process emission ratio per tonne) plus fuel CO2 on a "cement emission" bus, each with a vent link to the atmosphere and, with industry.process_emissions_cc, a capture retrofit link (steel emission CC, cement emission CC), so they scale with the route the model picks rather than with the route shares.

### Mechanism

JRC-IDEES s_emi rows -> tCO2/t ratios -> x nodal production -> "process emission" columns in industrial_energy_demand_per_node -> loads on spatial.co2.process_emissions; capture competes with venting endogenously wherever CO2 transport/storage is available.

### Not covered

Process emissions are fixed per tonne and route — no endogenous abatement other than capture and exogenous route-share dicts (and, with the routes switch, the steel and cement route choice); no clinker-substitution or novel-cement chemistry options.
