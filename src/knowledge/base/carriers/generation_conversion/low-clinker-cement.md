---
id: low-clinker-cement
title: Low-clinker cement
summary: 'Cutting cement CO2 by substituting clinker with supplementary cementitious
  materials (SCMs, calcined clays, limestone fillers) — reducing both process emissions
  from calcination and kiln fuel demand per tonne of cement.

  '
when_to_use:
- low clinker cement
- clinker substitution / clinker ratio
- SCM / calcined clay / LC3 cement
- reduce cement process emissions
- green cement
- cement decarbonisation
- cement kiln fuel
- cement energy demand
- clinker substitution
- alternative cement chemistry
- cement process emissions
- decarbonise cement
- SCM / fly ash / calcined clay cement
- cement kiln fuel switching
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_industry_sector_ratios.py:nonmetalic_mineral_products;
      scripts/build_industrial_production_per_country_tomorrow.py:HVC_primary_fraction;
      scripts/prepare_sector_network.py:process emissions CC; scripts/build_industrial_distribution_key.py:clinker_cement_ratio;
      scripts/prepare_sector_network.py:cement_kiln_parameters
  levers:
  - key: industry.sector_ratios_fraction_future
    effect: Blends today's cement intensities towards the future ratios (fuel-switching
      to methane/biomass, electrified grinding) — affects energy, not the calcination
      emission factor path.
    default: '{2020: 0.0, ..., 2050: 1.0}'
    provenance: config/config.default.yaml:sector_ratios_fraction_future; scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future
  - key: sector.co2_sequestration_potential
    effect: Per-horizon cap on sequestered CO2 — governs how much captured cement
      process CO2 can actually be stored.
    default: '{2020: 0, 2025: 0, 2030: 40, 2035: 100, 2040: 180, 2045: 250, 2050:
      250} (MtCO2/a)'
    provenance: config/config.default.yaml:co2_sequestration_potential; scripts/solve_network.py:add_co2_sequestration_limit
  - key: sector.industry
    effect: Master switch for industry demand incl. cement.
    default: 'true'
    provenance: config/config.default.yaml:industry; scripts/prepare_sector_network.py:add_industry
  - key: sector.endogenous_sectors
    effect: 'With cement listed: a cement kiln link per node at the exogenous Cement
      intensities, kiln CO2 (process plus fuel) vented or captured by the cement emission
      CC retrofit.'
    default: '[]'
    provenance: config/config.default.yaml:endogenous_sectors; scripts/prepare_sector_network.py:cement_kiln_parameters
  - key: industry.process_emissions_cc
    effect: false drops the exogenous 'process emissions CC' link (no capture of the
      exogenous process-emission load).
    default: 'true'
    provenance: config/config.default.yaml:process_emissions_cc; scripts/prepare_sector_network.py:process_emissions_cc
  boundary:
  - variant: capture cement process emissions instead of reducing clinker
    rung: L0
    note: 'already endogenous — the ''process emissions CC'' link (cement capture
      cost row) is added by default (industry.process_emissions_cc: true); sequestration
      limits and CO2 network govern uptake (see industrial-ccs carrier card)'
  - variant: capture retrofit on the cement kiln (calcination plus fuel CO2)
    rung: L0
    note: 'cement in sector.endogenous_sectors with industry.process_emissions_cc
      (see [[cement-routes-endogenous]] and the method [[industry-routes-endogenous]]):
      ''<node> cement CC'' (cement carbon capture retrofit, capture rate and electricity
      from technology-data) competes with the vent link per node'
  - variant: endogenous kiln fuel choice (gas vs hydrogen vs CC)
    rung: L0
    note: 'sector.industry_heat.enable: true (method industry-heat-endogenous): most
      cement heat sits in the heat500+ industry band with gas, gas CC and hydrogen
      firing competing (hydrogen at a placeholder cost, no electric kiln), see industry-process-heat-endogenous.
      With cement in sector.endogenous_sectors, cement leaves the bands and its kiln
      picks among solid biomass, gas and waste on the ''cement heat'' bus instead
      (no hydrogen there).'
  - variant: 'lower clinker ratio: cut cement process emissions per tonne by X%'
    rung: L2
    note: 'exogenous path: no config key — scale the ''process emission'' entry of
      the Cement block in build_industry_sector_ratios.py (future ratios) and note
      today''s country ratios blend in via fraction_future; alternatively post-process
      the industry_sector_ratios_{year} resource (L3). The endogenous cement kiln
      reads the same ratios, so the edit carries over to it'
  - variant: lower clinker ratio on the endogenous cement route
    rung: L2
    note: the kiln keeps the exogenous Cement ratios, so the same ratio edit as on
      the exogenous path applies (or a scaling in cement_kiln_parameters); a 'cement
      finishing,clinker-input' row in data/custom_costs.csv only changes the kiln
      capex
  - variant: lower cement demand (material efficiency)
    rung: L2
    note: no cement demand factor exists (contrast sector.HVC_demand_factor for chemicals);
      scale the Cement column in build_industrial_production_per_country(_tomorrow)
      — a one-line edit
  - variant: SCM/calcined-clay production as a technology with its own energy demand
    rung: L5
    note: needs new material-flow representation (clinker vs SCM buses, calcination
      link at ~800 °C, availability data) — nothing to build on
  - variant: endogenous clinker-substitution vs capture trade-off
    rung: L5
    note: requires clinker share as a decision variable — bespoke components plus
      cost data; the routes switch keeps the exogenous intensities per tonne of cement,
      so only capture and kiln fuel are chosen
  - variant: re-site cement production
    rung: L3
    note: edit the GEM cement tracker input (rule retrieve_gem_gcct) or the capacity
      logic in prepare_gem_cement_database (L2)
  where:
  - change: cement energy and process-emission intensities
    anchor: scripts/build_industry_sector_ratios.py::nonmetalic_mineral_products (Cement
      block)
    provenance: scripts/build_industry_sector_ratios.py:nonmetalic_mineral_products
  - change: cement production tomorrow (currently pass-through)
    anchor: scripts/build_industrial_production_per_country_tomorrow.py (add a Cement
      scaling analogous to the HVC block)
    provenance: scripts/build_industrial_production_per_country_tomorrow.py:HVC_primary_fraction
  - change: process emission venting vs capture
    anchor: scripts/prepare_sector_network.py::add_industry ('process emissions' and
      'process emissions CC' links)
    provenance: scripts/prepare_sector_network.py:process emissions CC
  - change: cement siting from GEM tracker
    anchor: scripts/build_industrial_distribution_key.py::prepare_gem_cement_database
      and the cement key block
    provenance: scripts/build_industrial_distribution_key.py:prepare_gem_cement_database
  - change: endogenous cement kiln and kiln capture retrofit
    anchor: scripts/prepare_sector_network.py::add_industry (cement block) and cement_kiln_parameters
    provenance: scripts/prepare_sector_network.py:cement_kiln_parameters
  data_dependencies:
  - input: JRC-IDEES Non-metallic mineral products sheets
    required_for: cement intensities and calcination emissions
    availability: retrieved by the workflow (rule retrieve_jrc_idees)
  - input: GEM Global Cement and Concrete Tracker xlsx
    required_for: nodal cement distribution (clinker/integrated/grinding capacities)
    availability: retrieved by the workflow from the archive (rule retrieve_gem_gcct)
  - input: cost row 'cement capture' in the technology-data costs file
    required_for: the capture alternative to clinker reduction
    availability: exists by default via retrieve_costs
  - input: SCM / calcined clay availability and cost data
    required_for: any real clinker-substitution technology
    availability: absent — would have to be sourced
---

## pypsa-eur

### Approach

Nothing clinker-substitution-specific. Cement exists as an exogenous demand sector: build_industry_sector_ratios::nonmetalic_mineral_products derives MWh/t and tCO2/t from JRC-IDEES ("Cement: Clinker production (kilns)" fuels kept as biomass plus everything-else-to-methane; calcination process emissions per tonne from the IDEES emissions sheet). Cement tonnage passes UNCHANGED through build_industrial_production_per_country_tomorrow — unlike steel, aluminium and HVC, cement has NO future-route lever there. Process emissions become part of the "process emissions" Load in add_industry, which can be vented or captured by the "process emissions CC" Link (cement capture cost row; present unless industry.process_emissions_cc is false) — capture, not clinker reduction, is the model's only endogenous cement-CO2 measure. Kiln fuel is a flat exogenous load by default; with sector.industry_heat.enable it becomes mostly a heat500+ industry band demand where gas, gas CC and hydrogen firing compete. With cement in sector.endogenous_sectors (empty by default, see cement-routes-endogenous and the method industry-routes-endogenous) the cement block of add_industry models cement as a tonnage bus met by one "<node> cement kiln" link per node that keeps the exogenous Cement intensities per tonne of cement (cement_kiln_parameters: the country's fuel ratio as kiln heat, its electricity and its process emission ratio); the process and fuel CO2 land on a "cement emission" bus, vented or, with industry.process_emissions_cc, captured by the retrofit link "<node> cement CC" (technology-data "cement carbon capture retrofit"). The technology-data clinker-input only scales the kiln capex. Spatially, cement is distributed by the GEM cement tracker with a hardcoded clinker_cement_ratio = 0.737 (used only as a capacity conversion in the distribution key, not as a modelling lever).

### Mechanism

rule build_industry_sector_ratios (Cement block) -> rule build_industry_sector_ratios_intermediate (today/future blend via industry.sector_ratios_fraction_future) -> rule build_industrial_production_per_country(_tomorrow) -> rule build_industrial_distribution_key (prepare_gem_cement_database, clinker/integrated/grinding capacity logic) -> rule build_industrial_energy_demand_per_node -> add_industry ("process emissions" load + fuel/electricity loads).

### Not covered

No clinker-share parameter anywhere in config — neither production tonnage nor the process-emission intensity (tCO2/t cement) can be reduced from config to represent SCM substitution (the endogenous route takes the same process-emission ratio per tonne of cement). No SCM/calcined clay technology, availability data or cost row. No distinction between clinker and cement as products in the energy model in either mode (only the distribution key knows the difference), so no clinker trade between nodes. No endogenous choice between clinker substitution and capture — capture is available, substitution is not representable without edits. Cement demand is not price-elastic.
