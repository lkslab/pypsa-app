---
id: electric-arc-furnace
title: Electric arc furnace (EAF) steel
summary: 'Steelmaking in electric arc furnaces — scrap-based secondary steel and the
  electric half of the DRI+EAF route — as the electricity-intensive alternative to
  coal-based integrated steelworks.

  '
when_to_use:
- electric arc furnace
- EAF steel
- secondary steel / scrap steel recycling
- electrify steel production
- steel electricity demand
- shift from blast furnace to EAF
- steel primary vs secondary share
- St_primary_fraction / DRI_fraction levers
- where are the EAF plants located
- 'pypsa-eur sector names: Electric arc, DRI + Electric arc, Integrated steelworks'
- add electric arc furnace steel
- EAF steelmaking
- switch steel from blast furnace to electric arc
- scrap-based steel
- electrify the steel industry
- green steel via electric furnaces
- decarbonise steel production
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_industry_sector_ratios.py:iron_and_steel; scripts/build_industrial_production_per_country_tomorrow.py:St_primary_fraction;
      scripts/build_industrial_distribution_key.py:Nominal EAF steel capacity (ttpa);
      scripts/build_industrial_energy_demand_per_node.py; scripts/prepare_sector_network.py:industry
      electricity; scripts/build_industrial_energy_demand_per_node.py:ENDOGENOUS_SUBSECTORS
  levers:
  - key: industry.St_primary_fraction
    effect: Per-horizon fraction of total steel from primary routes; lowering it grows
      the scrap-EAF residual ('Electric arc' = total - DRI - Integrated).
    default: '{2020: 0.6, ..., 2050: 0.3}'
    provenance: config/config.default.yaml:St_primary_fraction; scripts/build_industrial_production_per_country_tomorrow.py:St_primary_fraction
  - key: industry.DRI_fraction
    effect: Per-horizon fraction of persistent primary steel produced as 'DRI + Electric
      arc' (also an EAF-based route); the rest stays 'Integrated steelworks'. Dormant
      for primary steel with the routes switch on.
    default: '{2020: 0, 2025: 0, 2030: 0.05, ..., 2050: 1}'
    provenance: config/config.default.yaml:DRI_fraction; scripts/build_industrial_production_per_country_tomorrow.py:dri_fraction
  - key: industry.sector_ratios_fraction_future
    effect: Progress from today's country-specific steel energy intensities towards
      the future best-in-class EAF ratios (0 = today, 1 = fully future).
    default: '{2020: 0.0, 2025: 0.05, 2030: 0.2, ..., 2050: 1.0}'
    provenance: config/config.default.yaml:sector_ratios_fraction_future; scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future
  - key: sector.industry
    effect: Master switch — false removes add_industry and with it all steel demand.
    default: 'true'
    provenance: config/config.default.yaml:industry; scripts/prepare_sector_network.py:add_industry
  - key: industry.reference_year
    effect: Base year for today's industrial production statistics from which the
      future route split is derived.
    default: '2023'
    provenance: config/config.default.yaml:reference_year; rules/build_sector.smk:build_industrial_production_per_country
  - key: sector.endogenous_sectors
    effect: 'With steel listed: the primary EAF becomes an extendable link fed by
      DRI hbi, competing with the BOF on cost and CO2; secondary EAF unchanged.'
    default: '[]'
    provenance: config/config.default.yaml:endogenous_sectors; scripts/prepare_sector_network.py:add_industry
  boundary:
  - variant: more/less scrap-EAF steel (change secondary share)
    rung: L1
    note: lower/raise industry.St_primary_fraction for the relevant horizons — EAF
      production is the residual
  - variant: full EAF steel system by 2040
    rung: L1
    note: 'St_primary_fraction: {2040: 0} (all steel secondary) or combine with DRI_fraction:
      {2040: 1} to keep primary but make it DRI+EAF'
  - variant: country-specific route shares
    rung: L2
    note: the fractions are EU-wide scalars applied uniformly (fraction_persistent_primary
      uses EU totals in build_industrial_production_per_country_tomorrow); per-country
      shares need a small edit there
  - variant: change EAF electricity intensity
    rung: L2
    note: no config key — the intensity is computed from JRC-IDEES in iron_and_steel
      (build_industry_sector_ratios.py); edit that function or post-process the industry_sector_ratios.csv
      resource (L3)
  - variant: site EAF at different/new locations
    rung: L3
    note: distribution follows the GEM steel tracker xlsx (retrieve_gem_steel_plant_tracker);
      supply an edited data/gem_gspt file or adjust prepare_gem_steel_database filters
      (L2)
  - variant: endogenous EAF vs blast-furnace choice on cost/CO2
    rung: L0
    note: 'primary steel only: sector.endogenous_sectors: [steel] (see [[steel-routes-endogenous]]
      and the method [[industry-routes-endogenous]]); the secondary (scrap) EAF stays
      an exogenous electricity demand'
  - variant: scrap availability constraint on secondary steel
    rung: L5
    note: no scrap resource exists anywhere in the chain; needs new data and either
      a production-side constraint or network components
  - variant: flexible / load-shifting EAF operation
    rung: L5
    note: steel demand is a flat Load in both modes (the routes switch puts a flat
      steel load behind the EAF link, with no hbi or steel store); flexibility needs
      a Link+Store structure (bespoke)
  where:
  - change: EAF / DRI+EAF / integrated route energy intensities
    anchor: scripts/build_industry_sector_ratios.py::iron_and_steel (rule build_industry_sector_ratios)
    provenance: scripts/build_industry_sector_ratios.py:iron_and_steel; rules/build_sector.smk:build_industry_sector_ratios
  - change: route split between EAF, DRI+EAF and integrated steelworks
    anchor: scripts/build_industrial_production_per_country_tomorrow.py (St_primary_fraction
      / DRI_fraction application)
    provenance: scripts/build_industrial_production_per_country_tomorrow.py:fraction_persistent_primary
  - change: spatial allocation of EAF production (GEM steel tracker)
    anchor: scripts/build_industrial_distribution_key.py::prepare_gem_steel_database
      and ::build_nodal_distribution_key (steel_processes loop)
    provenance: scripts/build_industrial_distribution_key.py:prepare_gem_steel_database;
      scripts/build_industrial_distribution_key.py:steel_processes
  - change: attachment of steel energy as network loads
    anchor: scripts/prepare_sector_network.py::add_industry (rule compose_network)
    provenance: scripts/prepare_sector_network.py:add_industry
  - change: primary EAF link of the endogenous routes
    anchor: scripts/prepare_sector_network.py::add_industry (steel block, the ' EAF'
      link)
    provenance: scripts/prepare_sector_network.py:add_industry
  data_dependencies:
  - input: JRC-IDEES Iron and steel sheets (FC_IND_IS_EA_E for Electric arc)
    required_for: today's and future EAF energy intensities
    availability: retrieved by the workflow (rule retrieve_jrc_idees); EU27 coverage,
      non-EU countries filled from production-weighted averages
  - input: GEM Global Steel Plant Tracker xlsx (EAF capacity, status, retirement dates)
    required_for: nodal distribution of EAF production
    availability: retrieved by the workflow (rule retrieve_gem_steel_plant_tracker);
      population fallback where a country has no plants
  - input: industrial production per country (JRC-IDEES + supplementary statistics)
    required_for: steel tonnages the route split acts on
    availability: must be built (rule build_industrial_production_per_country)
---

## pypsa-eur

### Approach

EAF steel is covered on the demand side, active by default in sector runs. Three steel routes exist as production columns: "Electric arc" (scrap EAF), "DRI + Electric arc" and "Integrated steelworks". build_industry_sector_ratios::iron_and_steel derives the future EAF energy intensity (MWh/t) from JRC-IDEES: EAF electricity plus fully electrified furnaces/refining/rolling and product finishing, smelters converted to methane, plus low-enthalpy heat. Route shares are exogenous config ramps applied EU-wide in build_industrial_production_per_country_tomorrow: industry.St_primary_fraction (default 0.6 in 2020 -> 0.3 in 2050) shrinks primary steel; "Electric arc" production is computed as the residual total_steel - DRI - Integrated steelworks, so secondary EAF grows automatically. Country ratios are blended between today's JRC-IDEES intensities and the future best-in-class values by industry.sector_ratios_fraction_future (build_industry_sector_ratios_intermediate). Spatially, EAF production is distributed to buses by the GEM Global Steel Plant Tracker: per country, capacities from "Nominal EAF steel capacity (ttpa)" (status operating/construction/operating pre-retirement/retired, retirement after 2025) form the nodal key (build_nodal_distribution_key, steel_processes list). The resulting energy lands in prepare_sector_network::add_industry as flat loads: "industry electricity" on the AC bus, "gas for industry", and "low-temperature heat for industry" on the district-heating heat bus. With steel in sector.endogenous_sectors (empty by default, see steel-routes-endogenous and the method industry-routes-endogenous) the primary EAF becomes a network component: the steel block of add_industry adds an extendable "<node> EAF" link (technology-data "electric arc furnace": electricity and hot briquetted iron in, steel out, with capital cost and lifetime) fed by the DRI furnace, competing with the coal BOF for the per-node primary steel load; the secondary (scrap) "Electric arc" route stays an exogenous electricity demand as above.

### Mechanism

rule build_industry_sector_ratios (scripts/build_industry_sector_ratios.py:: iron_and_steel) -> rule build_industry_sector_ratios_intermediate (today/future blend) -> rule build_industrial_production_per_country -> rule build_industrial_production_per_country_tomorrow (route split) -> rule build_industrial_distribution_key (GEM steel tracker, prepare_gem_steel_database) -> rule build_industrial_production_per_node -> rule build_industrial_energy_demand_per_node -> rule compose_network runs add_industry, which attaches the flat loads and rescales national electricity demand downward by "current electricity" before re-adding "industry electricity".

### Not covered

By default there is no EAF component in the network — no capacity, capital cost, dispatch or flexibility; steel is a fixed annual energy demand spread flat over all snapshots (p_set = annual/8760). The routes switch adds a primary EAF link but not a secondary one: scrap EAF stays an exogenous load in both modes. No scrap resource: scrap availability never constrains the secondary share, which is purely the residual of the config ramps. Route choice is endogenous only for primary steel and only with the routes switch. Route fractions are single EU-wide scalars per horizon, not per country. Steel process heat has no temperature resolution and no endogenous supply choice: like every other sector it arrives as flat per-carrier loads from build_industrial_energy_demand_per_node. No demand-side flexibility on EAF electricity.
