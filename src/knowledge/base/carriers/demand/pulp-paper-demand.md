---
id: pulp-paper-demand
title: Pulp, paper & printing demand
summary: 'Industrial energy demand of the pulp, paper and printing sector — electricity,
  process steam/heat and fuel use of pulping, paper machines and printing — and how
  it is quantified, located, projected and served in the model.

  '
when_to_use:
- add or change pulp and paper industry demand
- paper mill energy consumption
- pulp production electricity and steam demand
- printing industry load
- electrify paper industry process heat
- decarbonise pulp and paper
- biomass / black liquor use in paper mills
- where are the paper mills in the model
- grow or shrink the paper sector in a scenario
- paper industry heat pumps or electric boilers
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - Process-level products (chemical vs mechanical pulp, paper grades) rather than
    one aggregate subsector
  - Temperature-banded process heat and cooling demand per process
  - Cross-cutting technologies (steam systems, motors) shared across subsectors
  - Efficiency-measure diffusion over time instead of a single best-in-class blend
    factor
  sources:
  - https://www.forecast-model.eu/
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_industrial_energy_demand_per_country_today.py:FC_IND_PPP_PU_E;
      scripts/build_industry_sector_ratios.py:pulp_paper_printing; scripts/build_industrial_production_per_node.py:sector_mapping;
      scripts/prepare_sector_network.py:add_industry
  levers:
  - key: sector.industry
    effect: Master switch for industrial demand incl. pulp, paper & printing.
    default: 'true'
    provenance: config/config.default.yaml:industry; scripts/prepare_sector_network.py:options["industry"]
  - key: industry.sector_ratios_fraction_future
    effect: Per-year blend between today's country energy intensities and the future
      best-in-class ratios (1.0 = fully transformed sector ratios).
    default: '{2020: 0.0, 2025: 0.05, 2030: 0.2, 2035: 0.45, 2040: 0.7, 2045: 0.85,
      2050: 1.0}'
    provenance: config/config.default.yaml:sector_ratios_fraction_future; scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future
  - key: industry.reference_year
    effect: JRC-IDEES year for today's energy demand and production.
    default: '2023'
    provenance: config/config.default.yaml:reference_year; scripts/build_industrial_production_per_country.py:reference_year
  - key: industry.hotmaps_locate_missing
    effect: Geocodes hotmaps industrial sites without coordinates (affects 'Paper
      and printing' site coverage for the spatial key).
    default: 'false'
    provenance: config/config.default.yaml:hotmaps_locate_missing; scripts/build_industrial_distribution_key.py:hotmaps_locate_missing
  boundary:
  - variant: Let the model choose how paper process heat is supplied (electrify vs
      biomass vs gas vs H2)
    rung: L0
    note: 'sector.industry_heat.enable: true (method industry-heat-endogenous): paper
      and printing heat split into bands (pulp production is in sector.industry_heat.exclude_sectors
      by default and keeps its exogenous fuels; take it out of the list to band it
      at 99% heat100-200) where biomass steam boilers compete with the industrial
      heat pump, the electric boiler and gas — industry-process-heat-endogenous.'
  - variant: Faster/slower efficiency transformation of the sector
    rung: L1
    note: industry.sector_ratios_fraction_future per-year values.
  - variant: Change pulp/paper production trajectory (growth, decline, relocation)
    rung: L2
    note: No config key — build_industrial_production_per_country_tomorrow leaves
      these sectors untouched; add a scaling for the pulp/paper columns there (small
      localised edit).
  - variant: Change the exogenous future carrier assumption (e.g. steam to hydrogen
      instead of biomass)
    rung: L2
    note: Edit pulp_paper_printing() in build_industry_sector_ratios.py.
  - variant: Add explicit black-liquor recovery-boiler / CHP at mills
    rung: L5
    note: Absent; needs new component logic (mill-level byproduct fuel supply) beyond
      the demand chain.
  where:
  - change: Production trajectory
    anchor: rule build_industrial_production_per_country_tomorrow / its script
    provenance: scripts/build_industrial_production_per_country_tomorrow.py:industrial_production_per_country_tomorrow
  - change: Exogenous future intensities
    anchor: pulp_paper_printing() in build_industry_sector_ratios.py
    provenance: scripts/build_industry_sector_ratios.py:pulp_paper_printing
  - change: Spatial allocation
    anchor: hotmaps 'Paper and printing' Subsector keys in build_industrial_distribution_key.py;
      sector_mapping in build_industrial_production_per_node.py
    provenance: scripts/build_industrial_distribution_key.py:prepare_hotmaps_database;
      scripts/build_industrial_production_per_node.py:sector_mapping
  - change: Load placement per carrier
    anchor: add_industry in prepare_sector_network.py
    provenance: scripts/prepare_sector_network.py:add_industry
  data_dependencies:
  - input: JRC-IDEES 2021/2023 EnergyBalance + Industry workbooks (rule retrieve_jrc_idees)
    required_for: today's demand, production, sector ratios
    availability: exists by default via retrieval; EU27 detail, non-EU27 scaled by
      Eurostat ratios
  - input: Eurostat energy balances
    required_for: non-EU27 country scaling
    availability: exists by default via retrieval
  - input: Hotmaps Industrial_Database.csv (rule retrieve_hotmaps_industrial_sites)
    required_for: '''Paper and printing'' site-based distribution keys'
    availability: exists by default via retrieval; population fallback where no sites
  demand_dimensions:
    driver: Physical production (kt pulp/paper, kt paper eq. printing) x MWh/t sector
      ratios per country
    spatial: Hotmaps 'Paper and printing' sites weighted by ETS/EPRTR emissions; population
      fallback
    temporal: Annual-constant loads (p_set = annual/nhours)
    scenario: planning_horizons drives sector_ratios_fraction_future interpolation;
      production constant across horizons for this sector
---

## pypsa-eur

### Approach

Pulp production, Paper production and Printing and media reproduction as three separate subsectors with physical production (kt), country-specific energy intensities per carrier and plant-site spatial allocation.

### Mechanism

build_industrial_energy_demand_per_country_today reads JRC-IDEES energy-balance sheets FC_IND_PPP_PU_E (Pulp production), FC_IND_PPP_PA_E (Paper production) and FC_IND_PPP_PR_E (Printing and media reproduction) per country; build_industrial_production_per_country reads production 'Pulp production (kt)', 'Paper production  (kt)', 'Printing and media reproduction (kt paper eq.)' from the PPA Industry sheet (non-EU27 scaled by Eurostat energy ratios). build_industry_sector_ratios derives future best-in-class MWh/t (pulp_paper_printing: pulping thermal and paper-machine/product-finishing steam assigned to biomass, the rest electrified; no process emissions); build_industry_sector_ratios_intermediate blends today's ratios toward these with industry.sector_ratios_fraction_future. Production is unchanged into the future (build_industrial_production_per_country_tomorrow only modifies steel/aluminium/HVC), nodally distributed by hotmaps 'Paper and printing' sites (sector_mapping in build_industrial_production_per_node), multiplied with ratios in build_industrial_energy_demand_per_node, and turned into loads in add_industry as constant exogenous loads.

### Not covered

No explicit black-liquor byproduct credit or recovery-boiler representation — pulping thermal demand is simply carried as solid biomass (the string 'black liquor' does not occur in the code); no production growth/decline lever for this sector (production tomorrow = today); no route-switching key like steel's primary fractions and no temperature-resolved process heat — fuel switching is only reachable through the exogenous future ratios; loads are annual-constant (no intra-year profile).
