---
id: h2-dri-steel
title: Hydrogen direct reduced iron (H2-DRI) steel
summary: 'Primary steelmaking via hydrogen direct reduction of iron ore followed by
  an electric arc furnace (DRI+EAF) — replacing the coke-based blast furnace route
  with hydrogen and electricity.

  '
when_to_use:
- hydrogen steel / green steel
- H2-DRI
- direct reduced iron
- DRI + EAF route
- decarbonise primary steel
- steel hydrogen demand
- replace blast furnaces with DRI
- DRI_fraction / H2_DRI parameters
- 'pypsa-eur sector name: DRI + Electric arc'
- hydrogen steel
- direct reduced iron with hydrogen
- green steel
- steel from hydrogen
- hydrogen demand from industry
- decarbonise steel with H2
- sponge iron
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_industry_sector_ratios.py:H2_DRI; scripts/build_industrial_production_per_country_tomorrow.py:dri_fraction;
      scripts/prepare_sector_network.py:H2 for industry; scripts/build_industrial_energy_demand_per_node.py;
      scripts/build_industrial_distribution_key.py:steel_processes; scripts/build_industrial_energy_demand_per_node.py:ENDOGENOUS_SUBSECTORS
  levers:
  - key: industry.DRI_fraction
    effect: Per-horizon fraction of persistent primary steel produced via H2-DRI+EAF;
      the rest stays as integrated steelworks. Dormant for primary steel once steel
      is in sector.endogenous_sectors.
    default: '{2020: 0, 2025: 0, 2030: 0.05, 2035: 0.2, 2040: 0.4, 2045: 0.7, 2050:
      1}'
    provenance: config/config.default.yaml:DRI_fraction; scripts/build_industrial_production_per_country_tomorrow.py:dri_fraction
  - key: industry.H2_DRI
    effect: Hydrogen intensity of the DRI shaft in MWh H2 per tonne steel.
    default: '1.7'
    provenance: config/config.default.yaml:H2_DRI; scripts/build_industry_sector_ratios.py:H2_DRI
  - key: industry.elec_DRI
    effect: Additional electricity of the DRI shaft in MWh per tonne steel, added
      on top of the EAF electricity.
    default: '0.322'
    provenance: config/config.default.yaml:elec_DRI; scripts/build_industry_sector_ratios.py:elec_DRI
  - key: industry.St_primary_fraction
    effect: Sets how much primary steel persists at all — the pool the DRI_fraction
      acts on; the remainder becomes scrap-EAF.
    default: '{2020: 0.6, ..., 2050: 0.3}'
    provenance: config/config.default.yaml:St_primary_fraction; scripts/build_industrial_production_per_country_tomorrow.py:St_primary_fraction
  - key: industry.sector_ratios_fraction_future
    effect: Blend between today's and future best-in-class intensities for the non-DRI
      part of the route's energy demand.
    default: '{2020: 0.0, ..., 2050: 1.0}'
    provenance: config/config.default.yaml:sector_ratios_fraction_future; scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future
  - key: sector.endogenous_sectors
    effect: 'With steel listed: the DRI route becomes extendable H2 DRI / gas DRI
      reduction links, a DRI furnace and an EAF competing with a coal BOF on cost
      for a per-node steel load.'
    default: '[]'
    provenance: config/config.default.yaml:endogenous_sectors; scripts/prepare_sector_network.py:add_industry
  - key: sector.hbi_relocation
    effect: 'With the routes on: one EU hbi bus, so DRI can be built away from the
      steel sites (at hydrogen hubs) and the iron reaches the EAFs at no transport
      cost.'
    default: 'false'
    provenance: config/config.default.yaml:hbi_relocation; scripts/prepare_sector_network.py:hbi_relocation
  boundary:
  - variant: faster/slower H2-DRI rollout
    rung: L1
    note: reshape the industry.DRI_fraction ramp (with St_primary_fraction controlling
      how much primary steel survives)
  - variant: different DRI hydrogen or electricity intensity
    rung: L1
    note: industry.H2_DRI / industry.elec_DRI
  - variant: green-only DRI hydrogen (exclude SMR)
    rung: L1
    note: 'acts on the H2 supply side, not on steel: sector.SMR / sector.SMR_cc false
      removes fossil hydrogen options network-wide'
  - variant: natural-gas DRI as bridge technology
    rung: L0
    note: with steel in sector.endogenous_sectors the '<node> gas DRI reduction' link
      feeds the same DRI furnace from the gas bus (CO2 vented or captured); on the
      exogenous path there is still no NG-DRI column
  - variant: country-specific DRI shares
    rung: L2
    note: DRI_fraction is one EU-wide scalar per horizon, applied via EU-total scaling
      in build_industrial_production_per_country_tomorrow
  - variant: site DRI at green-field hydrogen hubs instead of legacy steel sites
    rung: L1
    note: 'sector.hbi_relocation: true together with the routes switch (one EU hbi
      bus, the DRI goes where hydrogen is cheapest, hbi moves free of cost); on the
      exogenous path edit the ''DRI + EAF'' branch of build_nodal_distribution_key
      (L2)'
  - variant: endogenous blast-furnace vs H2-DRI choice
    rung: L0
    note: with steel in sector.endogenous_sectors (see [[steel-routes-endogenous]]
      and the method [[industry-routes-endogenous]])
  - variant: DRI plant with H2 storage flexibility on-site
    rung: L5
    note: the steel load is flat and there is no hbi or steel store; nodal H2 stores
      already buffer supply, but explicit DRI flexibility needs a bespoke Link+Store
      demand model
  where:
  - change: DRI+EAF intensity definition (H2_DRI, elec_DRI on top of EAF)
    anchor: scripts/build_industry_sector_ratios.py::iron_and_steel (sector 'DRI +
      Electric arc')
    provenance: scripts/build_industry_sector_ratios.py:iron_and_steel
  - change: DRI production phase-in
    anchor: scripts/build_industrial_production_per_country_tomorrow.py (dri = dri_fraction
      * fraction_persistent_primary * ...)
    provenance: scripts/build_industrial_production_per_country_tomorrow.py:fraction_persistent_primary
  - change: DRI siting from GEM tracker
    anchor: scripts/build_industrial_distribution_key.py::build_nodal_distribution_key
      ('DRI + EAF' branch)
    provenance: scripts/build_industrial_distribution_key.py:build_nodal_distribution_key
  - change: hydrogen demand attachment to H2 buses
    anchor: scripts/prepare_sector_network.py::add_industry ('H2 for industry' Load)
    provenance: scripts/prepare_sector_network.py:H2 for industry
  - change: endogenous DRI route (H2 DRI / gas DRI reduction, DRI furnace, EAF, BOF,
      vent and capture)
    anchor: scripts/prepare_sector_network.py::add_industry (steel block)
    provenance: scripts/prepare_sector_network.py:add_industry
  data_dependencies:
  - input: GEM Global Steel Plant Tracker xlsx (BOF/OHF/iron capacities, announced
      plants, start/retired dates)
    required_for: nodal placement of DRI+EAF production
    availability: retrieved by the workflow (rule retrieve_gem_steel_plant_tracker)
  - input: JRC-IDEES Iron and steel data
    required_for: the EAF base intensity the DRI adders sit on
    availability: retrieved by the workflow (rule retrieve_jrc_idees)
  - input: nodal H2 buses with supply chain (electrolysis, SMR, H2 network, stores)
    required_for: serving the 'H2 for industry' load
    availability: exists by default in sector runs (add_h2 infrastructure chain)
---

## pypsa-eur

### Approach

Covered as an exogenously phased-in demand route. In build_industry_sector_ratios::iron_and_steel the "DRI + Electric arc" sector copies the "Electric arc" intensity and adds industry.H2_DRI (default 1.7 MWh H2 per tonne steel) as hydrogen demand plus industry.elec_DRI (0.322 MWh/t) as extra electricity for the DRI shaft. build_industrial_production_per_country_tomorrow moves industry.DRI_fraction of the persistent primary steel (itself set by industry.St_primary_fraction) from "Integrated steelworks" into "DRI + Electric arc" — the default ramp is 0 today, 0.05 in 2030, 1.0 in 2050, i.e. all remaining primary steel is H2-DRI by mid-century. The hydrogen lands in prepare_sector_network::add_industry as an "H2 for industry" Load directly on the nodal H2 buses, so HOW that hydrogen is made (electrolysis, SMR, SMR CC, imports) and moved (H2 pipelines) IS endogenous — the model co-optimises the upstream supply of DRI hydrogen even though the steel route itself is fixed. Spatially, DRI+EAF production is distributed by the GEM Global Steel Plant Tracker: build_nodal_distribution_key uses nominal BOF/OHF steel and iron capacities (today's primary sites as proxy for conversion) including "announced" plants starting by 2030, retirement filter after 2030. That is the default (exogenous) path. With steel in sector.endogenous_sectors (empty by default, see steel-routes-endogenous and the method industry-routes-endogenous) the steel block of add_industry makes the route a choice instead: per node a "DRI reduction" bus fed by "<node> H2 DRI reduction" (carrier H2 DRI, from the H2 bus) or "<node> gas DRI reduction" (carrier gas DRI, from the gas bus, its CO2 onto a "gas DRI emission" bus that is vented or captured), an extendable "<node> DRI" link (electricity plus reduction agent to hot briquetted iron on an hbi bus) carrying the technology-data "hydrogen direct iron reduction furnace" capital cost, lifetime and the DRI-ready iron-ore cost as marginal cost, and an extendable "<node> EAF" turning hbi and electricity into steel, competing against a coal-fired "<node> BOF" for a per-node steel load in tonnes.

### Mechanism

rule build_industry_sector_ratios -> rule build_industrial_production_per_country_tomorrow (dri = dri_fraction * fraction_persistent_primary * Integrated steelworks) -> rule build_industrial_distribution_key ("DRI + EAF" branch of the steel_processes loop) -> rule build_industrial_energy_demand_per_node -> add_industry attaches "H2 for industry" (H2 bus), "industry electricity" (AC bus), "gas for industry" and "low-temperature heat for industry" loads, all as flat exogenous ratios (no temperature bands, no supply choice inside industry).

### Not covered

On the default exogenous path no DRI plant exists in the network — no capacity, capital cost, or dispatch; the route is a fixed flat energy demand, hydrogen-only (there is no NG-DRI intensity column), its share a config ramp, and the integrated route's coal/coke ("coal for industry") vents its CO2 with no CC variant. The routes switch lifts those (DRI capacity, cost and ore cost, a gas DRI link, a cost-based BOF vs gas-DRI vs H2-DRI choice, a capture retrofit on the BOF and gas-DRI CO2) but its intensities are technology-data's, which do not match JRC-IDEES. In both modes: no hot briquetted iron trade between nodes (sector.hbi_relocation pools hbi on one EU bus at zero transport cost instead), no iron-ore or scrap material flows, a flat steel (or DRI hydrogen) demand over all snapshots with no hbi or steel store, although upstream H2 storage effectively buffers it.
